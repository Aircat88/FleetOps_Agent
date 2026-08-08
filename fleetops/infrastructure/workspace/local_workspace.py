"""Filesystem workspace with path confinement and optimistic write checks."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import difflib
import hashlib
import os
from pathlib import Path
import re
from uuid import uuid4

from fleetops.application.ports.workspace import (
    FileChange,
    BinaryContent,
    FileContent,
    FileEntry,
    SearchMatch,
    WorkspaceBoundaryError,
    WorkspaceConflictError,
)


class LocalWorkspace:
    def __init__(self, root: Path) -> None:
        self._root = root.expanduser().resolve()
        self._root.mkdir(parents=True, exist_ok=True)
        self._lock = asyncio.Lock()

    @property
    def root(self) -> Path:
        return self._root

    async def read(
        self, path: str, *, offset: int = 0, line_limit: int = 500, byte_limit: int = 64_000
    ) -> FileContent:
        return await asyncio.to_thread(self._read_sync, path, offset, line_limit, byte_limit)

    def _read_sync(self, path: str, offset: int, line_limit: int, byte_limit: int) -> FileContent:
        if offset < 0 or line_limit <= 0 or byte_limit <= 0:
            raise ValueError("read limits are invalid")
        resolved = self._resolve(path, must_exist=True)
        raw = resolved.read_bytes()
        text, encoding, bom = _decode(raw)
        newline = _detect_newline(text)
        lines = text.splitlines(keepends=True)
        selected = []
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
        truncated = index < len(lines)
        return FileContent(
            path=self._relative(resolved), text="".join(selected), content_hash=_hash(raw),
            encoding=encoding, newline=newline, bom=bom, total_lines=len(lines),
            next_offset=(index if truncated else None), truncated=truncated,
        )

    async def list(self, pattern: str = "**/*", *, limit: int = 500) -> tuple[FileEntry, ...]:
        return await asyncio.to_thread(self._list_sync, pattern, limit)

    def _list_sync(self, pattern: str, limit: int) -> tuple[FileEntry, ...]:
        if limit <= 0:
            raise ValueError("limit must be positive")
        values = []
        for path in sorted(self._root.glob(pattern), key=lambda item: item.as_posix().lower()):
            try:
                safe = self._require_confined(path, allow_missing=False)
            except WorkspaceBoundaryError:
                continue
            values.append(FileEntry(self._relative(safe), safe.is_dir(), None if safe.is_dir() else safe.stat().st_size))
            if len(values) >= limit:
                break
        return tuple(values)

    async def read_bytes(
        self, path: str, *, expected_hash: str | None = None, byte_limit: int = 50_000_000
    ) -> BinaryContent:
        resolved = self._resolve(path, must_exist=True)
        content = await asyncio.to_thread(resolved.read_bytes)
        if len(content) > byte_limit:
            raise ValueError("workspace file exceeds byte limit")
        digest = _hash(content)
        if expected_hash is not None and digest != expected_hash:
            raise WorkspaceConflictError("file changed since it was read")
        return BinaryContent(self._relative(resolved), content, digest)

    async def search(
        self, pattern: str, *, path_pattern: str = "**/*", limit: int = 200
    ) -> tuple[SearchMatch, ...]:
        return await asyncio.to_thread(self._search_sync, pattern, path_pattern, limit)

    def _search_sync(self, pattern: str, path_pattern: str, limit: int) -> tuple[SearchMatch, ...]:
        if limit <= 0:
            raise ValueError("limit must be positive")
        expression = re.compile(pattern)
        matches = []
        for path in sorted(self._root.glob(path_pattern), key=lambda item: item.as_posix().lower()):
            if not path.is_file() or path.is_symlink():
                continue
            try:
                text, _, _ = _decode(path.read_bytes())
            except (UnicodeDecodeError, OSError):
                continue
            for line_number, line in enumerate(text.splitlines(), 1):
                found = expression.search(line)
                if found:
                    matches.append(SearchMatch(self._relative(path), line_number, found.start() + 1, line[:500]))
                    if len(matches) >= limit:
                        return tuple(matches)
        return tuple(matches)

    async def create(self, path: str, content: str, *, overwrite: bool = False) -> FileChange:
        async with self._lock:
            return await asyncio.to_thread(self._create_sync, path, content, overwrite)

    def _create_sync(self, path: str, content: str, overwrite: bool) -> FileChange:
        destination = self._resolve(path, must_exist=False)
        if destination.exists() and not overwrite:
            raise WorkspaceConflictError("destination already exists")
        before = destination.read_bytes() if destination.exists() else None
        after = content.encode("utf-8")
        destination.parent.mkdir(parents=True, exist_ok=True)
        self._atomic_replace(destination, after)
        return _change(self._relative(destination), before, after)

    async def create_bytes(
        self, path: str, content: bytes, *, overwrite: bool = False
    ) -> FileChange:
        async with self._lock:
            return await asyncio.to_thread(self._create_bytes_sync, path, content, overwrite)

    def _create_bytes_sync(self, path: str, content: bytes, overwrite: bool) -> FileChange:
        destination = self._resolve(path, must_exist=False)
        if destination.exists() and not overwrite:
            raise WorkspaceConflictError("destination already exists")
        before = destination.read_bytes() if destination.exists() else None
        destination.parent.mkdir(parents=True, exist_ok=True)
        self._atomic_replace(destination, content)
        return _change(self._relative(destination), before, content, binary=True)

    async def edit(self, path: str, old: str, new: str, *, expected_hash: str) -> FileChange:
        async with self._lock:
            return await asyncio.to_thread(self._edit_sync, path, old, new, expected_hash)

    def _edit_sync(self, path: str, old: str, new: str, expected_hash: str) -> FileChange:
        destination = self._resolve(path, must_exist=True)
        before = destination.read_bytes()
        if _hash(before) != expected_hash:
            raise WorkspaceConflictError("file changed since it was read")
        text, encoding, bom = _decode(before)
        if text.count(old) != 1:
            raise WorkspaceConflictError("old text must match exactly once")
        replaced = text.replace(old, new, 1)
        after = _encode(replaced, encoding, bom)
        self._atomic_replace(destination, after)
        return _change(self._relative(destination), before, after)

    async def apply_patch(
        self, changes: Mapping[str, tuple[str | None, str | None]]
    ) -> tuple[FileChange, ...]:
        async with self._lock:
            return await asyncio.to_thread(self._apply_patch_sync, dict(changes))

    def _apply_patch_sync(
        self, changes: dict[str, tuple[str | None, str | None]]
    ) -> tuple[FileChange, ...]:
        prepared = []
        for relative, (expected_hash, replacement) in changes.items():
            destination = self._resolve(relative, must_exist=False)
            before = destination.read_bytes() if destination.exists() else None
            if expected_hash is not None and (before is None or _hash(before) != expected_hash):
                raise WorkspaceConflictError(f"file changed since it was read: {relative}")
            if expected_hash is None and before is not None and replacement is not None:
                raise WorkspaceConflictError(f"new file already exists: {relative}")
            after = None if replacement is None else replacement.encode("utf-8")
            prepared.append((destination, before, after))
        staged = []
        try:
            for destination, before, after in prepared:
                if after is None:
                    staged.append((destination, before, after, None))
                    continue
                destination.parent.mkdir(parents=True, exist_ok=True)
                temporary = destination.with_name(f".{destination.name}.{uuid4().hex}.tmp")
                with temporary.open("xb") as stream:
                    stream.write(after)
                    stream.flush()
                    os.fsync(stream.fileno())
                staged.append((destination, before, after, temporary))
            for destination, _, after, temporary in staged:
                if after is None:
                    destination.unlink(missing_ok=True)
                else:
                    os.replace(temporary, destination)
        except BaseException:
            for _, _, _, temporary in staged:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
            raise
        return tuple(_change(self._relative(path), before, after) for path, before, after in prepared)

    async def snapshot(self) -> Mapping[str, str]:
        return await asyncio.to_thread(self._snapshot_sync)

    def _snapshot_sync(self) -> Mapping[str, str]:
        return {
            self._relative(path): _hash(path.read_bytes())
            for path in self._root.rglob("*")
            if path.is_file() and not path.is_symlink()
        }

    async def diff(self, before: Mapping[str, str]) -> tuple[FileChange, ...]:
        current = await self.snapshot()
        changes = []
        for path in sorted(set(before) | set(current)):
            if before.get(path) == current.get(path):
                continue
            resolved = self._resolve(path, must_exist=False)
            raw = resolved.read_bytes() if resolved.exists() else None
            changes.append(FileChange(path, "delete" if raw is None else ("create" if path not in before else "edit"), before.get(path), current.get(path), ""))
        return tuple(changes)

    def _resolve(self, value: str, *, must_exist: bool) -> Path:
        relative = Path(value)
        if not value or relative.is_absolute() or ".." in relative.parts:
            raise WorkspaceBoundaryError("workspace path must be non-empty and relative")
        candidate = self._root / relative
        return self._require_confined(candidate, allow_missing=not must_exist)

    def _require_confined(self, path: Path, *, allow_missing: bool) -> Path:
        if allow_missing:
            ancestor = path.parent
            missing_parts = []
            while not ancestor.exists() and ancestor != self._root:
                missing_parts.append(ancestor.name)
                ancestor = ancestor.parent
            existing = ancestor.resolve(strict=True)
            resolved = existing.joinpath(*reversed(missing_parts), path.name)
        else:
            resolved = path.resolve(strict=True)
        if resolved == self._root or self._root not in resolved.parents:
            raise WorkspaceBoundaryError("path escapes workspace root")
        cursor = resolved.parent if allow_missing else resolved
        while cursor != self._root:
            if cursor.is_symlink():
                raise WorkspaceBoundaryError("symbolic links are not allowed")
            cursor = cursor.parent
        if not allow_missing and resolved.is_symlink():
            raise WorkspaceBoundaryError("symbolic links are not allowed")
        return resolved

    def _relative(self, path: Path) -> str:
        return path.relative_to(self._root).as_posix()

    @staticmethod
    def _atomic_replace(destination: Path, content: bytes) -> None:
        temporary = destination.with_name(f".{destination.name}.{uuid4().hex}.tmp")
        try:
            with temporary.open("xb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)


def _decode(raw: bytes) -> tuple[str, str, bool]:
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8"), "utf-8", True
    if raw.startswith(b"\xff\xfe"):
        return raw[2:].decode("utf-16-le"), "utf-16-le", True
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be"), "utf-16-be", True
    return raw.decode("utf-8"), "utf-8", False


def _encode(text: str, encoding: str, bom: bool) -> bytes:
    raw = text.encode(encoding)
    if not bom:
        return raw
    prefix = {"utf-8": b"\xef\xbb\xbf", "utf-16-le": b"\xff\xfe", "utf-16-be": b"\xfe\xff"}[encoding]
    return prefix + raw


def _detect_newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _hash(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _change(
    path: str, before: bytes | None, after: bytes | None, *, binary: bool = False
) -> FileChange:
    if binary:
        diff = f"Binary file {path} changed ({len(before or b'')} -> {len(after or b'')} bytes)"
    else:
        before_text = _decode(before)[0] if before is not None else ""
        after_text = _decode(after)[0] if after is not None else ""
        diff = "".join(difflib.unified_diff(before_text.splitlines(True), after_text.splitlines(True), fromfile=f"a/{path}", tofile=f"b/{path}"))
    operation = "create" if before is None else ("delete" if after is None else "edit")
    return FileChange(path, operation, _hash(before) if before is not None else None, _hash(after) if after is not None else None, diff)
