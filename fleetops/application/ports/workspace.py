"""Workspace file and search contracts."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePath
from typing import Mapping, Protocol


@dataclass(frozen=True, slots=True)
class FileContent:
    path: str
    text: str
    content_hash: str
    encoding: str
    newline: str
    bom: bool
    total_lines: int
    next_offset: int | None = None
    truncated: bool = False


@dataclass(frozen=True, slots=True)
class FileEntry:
    path: str
    is_directory: bool
    byte_count: int | None


@dataclass(frozen=True, slots=True)
class BinaryContent:
    path: str
    content: bytes
    content_hash: str


@dataclass(frozen=True, slots=True)
class SearchMatch:
    path: str
    line: int
    column: int
    preview: str


@dataclass(frozen=True, slots=True)
class FileChange:
    path: str
    operation: str
    before_hash: str | None
    after_hash: str | None
    diff: str


class WorkspaceConflictError(RuntimeError):
    pass


class WorkspacePartialError(RuntimeError):
    """A multi-file change stopped after deterministic prior changes committed."""

    def __init__(
        self,
        completed: tuple[FileChange, ...],
        incomplete_paths: tuple[str, ...],
        *,
        effect_unknown: bool,
    ) -> None:
        self.completed = completed
        self.incomplete_paths = incomplete_paths
        self.effect_unknown = effect_unknown
        super().__init__("remote workspace patch completed only partially")


class WorkspaceBoundaryError(ValueError):
    pass


class WorkspacePort(Protocol):
    @property
    def root(self) -> PurePath: ...
    async def read(self, path: str, *, offset: int = 0, line_limit: int = 500, byte_limit: int = 64_000) -> FileContent: ...
    async def read_bytes(self, path: str, *, expected_hash: str | None = None, byte_limit: int = 50_000_000) -> BinaryContent: ...
    async def list(self, pattern: str = "**/*", *, limit: int = 500) -> tuple[FileEntry, ...]: ...
    async def search(self, pattern: str, *, path_pattern: str = "**/*", limit: int = 200) -> tuple[SearchMatch, ...]: ...
    async def create(self, path: str, content: str, *, overwrite: bool = False) -> FileChange: ...
    async def create_bytes(self, path: str, content: bytes, *, overwrite: bool = False) -> FileChange: ...
    async def edit(self, path: str, old: str, new: str, *, expected_hash: str) -> FileChange: ...
    async def apply_patch(self, changes: Mapping[str, tuple[str | None, str | None]]) -> tuple[FileChange, ...]: ...
    async def snapshot(self) -> Mapping[str, str]: ...
    async def diff(self, before: Mapping[str, str]) -> tuple[FileChange, ...]: ...


class RemoteWorkspacePort(WorkspacePort, Protocol):
    """A scoped workspace rooted at one managed remote Linux directory."""

    @property
    def machine_id(self) -> str: ...

    @property
    def configuration_revision(self) -> int: ...

    @property
    def host_key_fingerprint(self) -> str: ...


class RemoteWorkspaceResolver(Protocol):
    async def resolve(
        self, machine_id: str, root_path: str, session_id: str
    ) -> RemoteWorkspacePort: ...
