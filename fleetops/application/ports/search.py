"""Provider-backed public web-search boundary."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True, slots=True)
class SearchRequest:
    query: str
    max_results: int = 5
    allowed_domains: tuple[str, ...] = ()
    blocked_domains: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SearchSource:
    title: str
    url: str
    snippet: str
    domain: str
    published_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class SearchResult:
    sources: tuple[SearchSource, ...]
    duration_ms: int
    truncated: bool = False


class SearchError(RuntimeError):
    def __init__(self, code: str, safe_message: str, *, retryable: bool = False) -> None:
        self.code = code
        self.safe_message = safe_message
        self.retryable = retryable
        super().__init__(safe_message)


class SearchPort(Protocol):
    async def search(self, request: SearchRequest) -> SearchResult: ...

    async def close(self) -> None: ...
