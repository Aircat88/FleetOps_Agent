"""Bounded HTTP/HTTPS fetch contracts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class WebRequest:
    url: str
    timeout_seconds: float = 20
    max_bytes: int = 2_000_000
    max_redirects: int = 5


@dataclass(frozen=True, slots=True)
class WebResult:
    requested_url: str
    final_url: str
    redirect_chain: tuple[str, ...]
    status_code: int
    media_type: str
    encoding: str | None
    content: bytes


class WebFetchError(RuntimeError):
    def __init__(self, code: str, safe_message: str, *, retryable: bool = False) -> None:
        self.code = code
        self.safe_message = safe_message
        self.retryable = retryable
        super().__init__(safe_message)


class WebPort(Protocol):
    async def fetch(self, request: WebRequest) -> WebResult: ...

