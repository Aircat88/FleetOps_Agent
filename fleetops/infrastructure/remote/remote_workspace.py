"""Scoped remote workspace backed by governed SFTP operations."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import PurePath, PurePosixPath
import re

from fleetops.application.ports.remote_access import (
    DispatchStatus, EffectStatus, MachineConnectionSpec, RemoteAccess, RemoteAccessError,
)
from fleetops.application.ports.workspace import (
    BinaryContent, FileChange, FileContent, FileEntry, RemoteWorkspacePort,
    RemoteWorkspaceResolver, SearchMatch, WorkspaceBoundaryError, WorkspaceConflictError,
    WorkspacePartialError,
)
from fleetops.infrastructure.workspace.content import (
    decode_content, detect_newline, encode_content, file_change, sha256,
)


class _SessionScopeAuthorizer:
    async def is_session_target_allowed(self, session_id: str, target_ids: tuple[str, ...]) -> bool: ...


class ScopedRemoteWorkspaceResolver(RemoteWorkspaceResolver):
    def __init__(self, remote: RemoteAccess, scope: _SessionScopeAuthorizer) -> None:
        self._remote = remote
        self._scope = scope

    async def resolve(
        self, machine_id: str, root_path: str, session_id: str
    ) -> RemoteWorkspacePort:
        if not await self._scope.is_session_target_allowed(session_id, (machine_id,)):
            raise PermissionError("Remote workspace is outside the current Session scope")
        root = _root_path(root_path)
        spec = await self._remote.connection_spec(machine_id)
        return RemoteWorkspace(self._remote, spec, root)


class RemoteWorkspace(RemoteWorkspacePort):
    """Make one absolute POSIX directory look like the local workspace contract."""

    def __init__(
        self, remote: RemoteAccess, spec: MachineConnectionSpec, root: PurePosixPath
    ) -> None:
        self._remote = remote
        self._spec = spec
        self._root = root

    @property
    def root(self) -> PurePath:
        return self._root

    @property
    def machine_id(self) -> str:
        return self._spec.machine_id

    @property
    def configuration_revision(self) -> int:
        return self._spec.config_revision

    @property
    def host_key_fingerprint(self) -> str:
        assert self._spec.host_key is not None
        return f"{self._spec.host_key.algorithm}:{self._spec.host_key.fingerprint}"

    async def read(
        self, path: str, *, offset: int = 0, line_limit: int = 500, byte_limit: int = 64_000
    ) -> FileContent:
        if offset < 0 or line_limit <= 0 or byte_limit <= 0:
            raise ValueError("read limits are invalid")
        relative, remote_path = self._path(path)
        result = await self._remote.read_file(
            self.machine_id,
            str(self._root),
            remote_path,
            byte_limit=max(byte_limit * 8, byte_limit),
        )
        raw = _required_content(result.content)
        text, encoding, bom = decode_content(raw)
        lines = text.splitlines(keepends=True)
        selected: list[str] = []
        used = 0
        index = offset
        while index < len(lines) and len(selected) < line_limit:
            encoded = lines[index].encode("utf-8")
            if selected and used + len(encoded) > byte_limit:
                break
            if not selected and len(encoded) > byte_limit:
                selected.append(encoded[:byte_limit].decode("utf-8", errors="ignore"))
                used = byte_limit
                index += 1
                break
            selected.append(lines[index])
            used += len(encoded)
            index += 1
        return FileContent(
            path=relative, text="".join(selected), content_hash=sha256(raw),
            encoding=encoding, newline=detect_newline(text), bom=bom,
            total_lines=len(lines), next_offset=(index if index < len(lines) else None),
            truncated=index < len(lines),
        )

    async def read_bytes(
        self, path: str, *, expected_hash: str | None = None, byte_limit: int = 50_000_000
    ) -> BinaryContent:
        relative, remote_path = self._path(path)
        result = await self._remote.read_file(
            self.machine_id,
            str(self._root),
            remote_path,
            byte_limit=byte_limit,
        )
        content = _required_content(result.content)
        digest = sha256(content)
        if expected_hash is not None and digest != expected_hash:
            raise WorkspaceConflictError("file changed since it was read")
        return BinaryContent(relative, content, digest)

    async def list(self, pattern: str = "**/*", *, limit: int = 500) -> tuple[FileEntry, ...]:
        if limit <= 0:
            raise ValueError("limit must be positive")
        entries = await self._remote.list_files(self.machine_id, str(self._root), pattern, limit=limit)
        values: list[FileEntry] = []
        for item in entries:
            remote = PurePosixPath(item.path)
            if self._root not in remote.parents:
                raise WorkspaceBoundaryError("remote adapter returned a path outside the workspace root")
            values.append(FileEntry(str(remote.relative_to(self._root)), item.is_directory, item.byte_count))
        return tuple(values)

    async def search(
        self, pattern: str, *, path_pattern: str = "**/*", limit: int = 200
    ) -> tuple[SearchMatch, ...]:
        if limit <= 0:
            raise ValueError("limit must be positive")
        expression = re.compile(pattern)
        matches: list[SearchMatch] = []
        for entry in await self.list(path_pattern, limit=2_000):
            if entry.is_directory:
                continue
            try:
                content = await self.read_bytes(entry.path, byte_limit=1_000_000)
                text, _, _ = decode_content(content.content)
            except (RemoteAccessError, UnicodeDecodeError, ValueError):
                continue
            for line_number, line in enumerate(text.splitlines(), 1):
                found = expression.search(line)
                if found is not None:
                    matches.append(SearchMatch(entry.path, line_number, found.start() + 1, line[:500]))
                    if len(matches) >= limit:
                        return tuple(matches)
        return tuple(matches)

    async def create(self, path: str, content: str, *, overwrite: bool = False) -> FileChange:
        relative, remote_path = self._path(path)
        before = await self._existing(remote_path)
        if before is not None and not overwrite:
            raise WorkspaceConflictError("destination already exists")
        result = await self._remote.write_file(
            self.machine_id,
            str(self._root),
            remote_path,
            content.encode("utf-8"),
            expected_hash=sha256(before) if before is not None else None,
            require_absent=before is None,
        )
        _require_completed_write(result.dispatch_status, result.effect_status)
        return file_change(relative, before, content.encode("utf-8"))

    async def create_bytes(self, path: str, content: bytes, *, overwrite: bool = False) -> FileChange:
        relative, remote_path = self._path(path)
        before = await self._existing(remote_path)
        if before is not None and not overwrite:
            raise WorkspaceConflictError("destination already exists")
        result = await self._remote.write_file(
            self.machine_id,
            str(self._root),
            remote_path,
            content,
            expected_hash=sha256(before) if before is not None else None,
            require_absent=before is None,
        )
        _require_completed_write(result.dispatch_status, result.effect_status)
        return file_change(relative, before, content, binary=True)

    async def edit(self, path: str, old: str, new: str, *, expected_hash: str) -> FileChange:
        relative, remote_path = self._path(path)
        before = await self._read_existing(remote_path)
        if sha256(before) != expected_hash:
            raise WorkspaceConflictError("file changed since it was read")
        text, encoding, bom = decode_content(before)
        if text.count(old) != 1:
            raise WorkspaceConflictError("old text must match exactly once")
        after = encode_content(text.replace(old, new, 1), encoding, bom)
        result = await self._remote.write_file(
            self.machine_id,
            str(self._root),
            remote_path,
            after,
            expected_hash=expected_hash,
            require_absent=False,
        )
        _require_completed_write(result.dispatch_status, result.effect_status)
        return file_change(relative, before, after)

    async def apply_patch(
        self, changes: Mapping[str, tuple[str | None, str | None]]
    ) -> tuple[FileChange, ...]:
        prepared: list[tuple[str, str, bytes | None, bytes | None, str | None]] = []
        for path, (expected_hash, replacement) in changes.items():
            relative, remote_path = self._path(path)
            before = await self._existing(remote_path)
            if expected_hash is not None and (before is None or sha256(before) != expected_hash):
                raise WorkspaceConflictError(f"file changed since it was read: {relative}")
            if expected_hash is None and before is not None and replacement is not None:
                raise WorkspaceConflictError(f"new file already exists: {relative}")
            prepared.append((relative, remote_path, before, replacement.encode("utf-8") if replacement is not None else None, expected_hash))

        completed: list[FileChange] = []
        for index, (relative, remote_path, before, after, expected_hash) in enumerate(prepared):
            try:
                if after is None:
                    if before is None:
                        continue
                    result = await self._remote.delete_file(
                        self.machine_id,
                        str(self._root),
                        remote_path,
                        expected_hash=expected_hash or sha256(before),
                    )
                else:
                    result = await self._remote.write_file(
                        self.machine_id,
                        str(self._root),
                        remote_path,
                        after,
                        expected_hash=expected_hash,
                        require_absent=before is None,
                    )
                _require_completed_write(result.dispatch_status, result.effect_status)
            except Exception as exc:
                raise WorkspacePartialError(
                    tuple(completed),
                    tuple(item[0] for item in prepared[index:]),
                    effect_unknown="unknown" in str(exc).lower(),
                ) from exc
            completed.append(file_change(relative, before, after))
        return tuple(completed)

    async def snapshot(self) -> Mapping[str, str]:
        values: dict[str, str] = {}
        for item in await self.list("**/*", limit=2_000):
            if not item.is_directory:
                values[item.path] = (await self.read_bytes(item.path)).content_hash
        return values

    async def diff(self, before: Mapping[str, str]) -> tuple[FileChange, ...]:
        current = await self.snapshot()
        changes: list[FileChange] = []
        for path in sorted(set(before) | set(current)):
            if before.get(path) == current.get(path):
                continue
            raw = (await self._existing(self._path(path)[1]))
            changes.append(FileChange(
                path, "delete" if raw is None else ("create" if path not in before else "edit"),
                before.get(path), current.get(path), "",
            ))
        return tuple(changes)

    def _path(self, path: str) -> tuple[str, str]:
        candidate = PurePosixPath(path)
        if not path or candidate.is_absolute() or ".." in candidate.parts:
            raise WorkspaceBoundaryError("workspace path must be non-empty and relative")
        return candidate.as_posix(), str(self._root / candidate)

    async def _existing(self, remote_path: str) -> bytes | None:
        try:
            return await self._read_existing(remote_path)
        except RemoteAccessError as exc:
            if exc.code == "remote_file_not_found":
                return None
            raise

    async def _read_existing(self, remote_path: str) -> bytes:
        result = await self._remote.read_file(
            self.machine_id,
            str(self._root),
            remote_path,
            byte_limit=50_000_000,
        )
        return _required_content(result.content)


def _root_path(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if not value or "\x00" in value or not path.is_absolute() or ".." in path.parts:
        raise WorkspaceBoundaryError("remote workspace root must be an absolute normalized POSIX path")
    return path


def _required_content(value: bytes | None) -> bytes:
    if value is None:
        raise RuntimeError("remote file response has no content")
    return value


def _require_completed_write(dispatch: DispatchStatus, effect: EffectStatus) -> None:
    if dispatch is DispatchStatus.UNKNOWN or effect is EffectStatus.UNKNOWN:
        raise RuntimeError("remote write result is unknown")
    if dispatch is not DispatchStatus.ACKNOWLEDGED or effect is not EffectStatus.SUCCEEDED:
        raise RuntimeError("remote write did not complete")
