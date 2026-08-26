"""Semantic-code navigation boundary used by the Phase 10 LSP Tool."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol


LspOperation = Literal["definition", "references", "hover", "document_symbol", "workspace_symbol"]


@dataclass(frozen=True, slots=True)
class LspQuery:
    operation: LspOperation
    workspace_root: str
    path: str | None = None
    content: str | None = None
    line: int | None = None
    character: int | None = None
    query: str | None = None


@dataclass(frozen=True, slots=True)
class LspLocation:
    path: str
    line: int
    character: int
    end_line: int | None = None
    end_character: int | None = None
    name: str | None = None
    kind: str | None = None
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class LspResult:
    locations: tuple[LspLocation, ...] = ()
    hover: str | None = None
    truncated: bool = False


class LspError(RuntimeError):
    def __init__(self, code: str, safe_message: str, *, retryable: bool = False) -> None:
        self.code = code
        self.safe_message = safe_message
        self.retryable = retryable
        super().__init__(safe_message)


class LspPort(Protocol):
    async def query(self, request: LspQuery) -> LspResult: ...

    async def close(self) -> None: ...
