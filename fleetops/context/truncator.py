"""UTF-8-safe model previews which never persist source content."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from fleetops.context.token_counter import TokenEstimator


class TruncationDirection(StrEnum):
    HEAD = "head"
    TAIL = "tail"
    HEAD_TAIL = "head_tail"


@dataclass(frozen=True, slots=True)
class TruncationResult:
    content: str
    truncated: bool
    original_bytes: int
    kept_bytes: int
    estimated_tokens: int


class ContextTruncator:
    def __init__(self, estimator: TokenEstimator) -> None:
        self._estimator = estimator

    def truncate(
        self,
        content: str,
        *,
        evidence_ref: str | None,
        max_tokens: int,
        max_bytes: int,
        max_chars: int,
        direction: TruncationDirection = TruncationDirection.HEAD,
    ) -> TruncationResult:
        if min(max_tokens, max_bytes, max_chars) <= 0:
            raise ValueError("truncation limits must be positive")
        original_bytes = len(content.encode("utf-8"))
        if self._fits(content, max_tokens, max_bytes, max_chars):
            return TruncationResult(
                content=content,
                truncated=False,
                original_bytes=original_bytes,
                kept_bytes=original_bytes,
                estimated_tokens=self._estimator.count_text(content),
            )

        marker = (
            f"[TRUNCATED original_bytes={original_bytes} "
            f"evidence_ref={evidence_ref or 'none'}]"
        )
        separator = "\n"
        fixed = marker + separator
        if not self._fits(fixed, max_tokens, max_bytes, max_chars):
            raise ValueError("truncation budget is too small for the marker")

        if direction is TruncationDirection.HEAD:
            body = self._largest_prefix(content, fixed, max_tokens, max_bytes, max_chars)
            preview = fixed + body
        elif direction is TruncationDirection.TAIL:
            body = self._largest_suffix(
                content, marker, max_tokens, max_bytes, max_chars
            )
            preview = body + separator + marker
        else:
            preview = self._head_tail(
                content, marker, max_tokens, max_bytes, max_chars
            )
        return TruncationResult(
            content=preview,
            truncated=True,
            original_bytes=original_bytes,
            kept_bytes=len(preview.encode("utf-8")),
            estimated_tokens=self._estimator.count_text(preview),
        )

    def _head_tail(
        self,
        content: str,
        marker: str,
        max_tokens: int,
        max_bytes: int,
        max_chars: int,
    ) -> str:
        best = marker
        low, high = 0, len(content) // 2
        while low <= high:
            size = (low + high) // 2
            candidate = f"{content[:size]}\n{marker}\n{content[-size:] if size else ''}"
            if self._fits(candidate, max_tokens, max_bytes, max_chars):
                best = candidate
                low = size + 1
            else:
                high = size - 1
        return best

    def _largest_prefix(
        self,
        content: str,
        fixed: str,
        max_tokens: int,
        max_bytes: int,
        max_chars: int,
    ) -> str:
        return self._largest_slice(
            content, fixed, max_tokens, max_bytes, max_chars
        )

    def _largest_suffix(
        self,
        content: str,
        marker: str,
        max_tokens: int,
        max_bytes: int,
        max_chars: int,
    ) -> str:
        best = ""
        low, high = 0, len(content)
        while low <= high:
            size = (low + high) // 2
            piece = content[-size:] if size else ""
            candidate = piece + "\n" + marker
            if self._fits(candidate, max_tokens, max_bytes, max_chars):
                best = piece
                low = size + 1
            else:
                high = size - 1
        return best

    def _largest_slice(
        self,
        content: str,
        fixed: str,
        max_tokens: int,
        max_bytes: int,
        max_chars: int,
    ) -> str:
        best = ""
        low, high = 0, len(content)
        while low <= high:
            size = (low + high) // 2
            piece = content[:size]
            candidate = fixed + piece
            if self._fits(candidate, max_tokens, max_bytes, max_chars):
                best = piece
                low = size + 1
            else:
                high = size - 1
        return best

    def _fits(self, content: str, tokens: int, byte_limit: int, chars: int) -> bool:
        return (
            len(content) <= chars
            and len(content.encode("utf-8")) <= byte_limit
            and self._estimator.count_text(content) <= tokens
        )
