"""Workspace file and search contracts."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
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


class WorkspaceBoundaryError(ValueError):
    pass


class WorkspacePort(Protocol):
    @property
    def root(self) -> Path: ...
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
