"""Bounded, conservative token estimators.

Adapted from internal reference:
design_guidelines/参考代码/hello_agents/context/token_counter.py.
FleetOps changes: bounded caches, CJK-aware fallback, and no hard tiktoken
dependency on the live read-only path.
"""

from __future__ import annotations

from functools import lru_cache
import math
from typing import Any, Protocol


class TokenEstimator(Protocol):
    def count_text(self, text: str) -> int: ...


def _is_cjk(character: str) -> bool:
    codepoint = ord(character)
    return (
        0x3400 <= codepoint <= 0x4DBF
        or 0x4E00 <= codepoint <= 0x9FFF
        or 0xF900 <= codepoint <= 0xFAFF
        or 0x3040 <= codepoint <= 0x30FF
        or 0xAC00 <= codepoint <= 0xD7AF
    )


@lru_cache(maxsize=4096)
def _heuristic_count(text: str) -> int:
    ascii_count = 0
    cjk_count = 0
    other_count = 0
    for character in text:
        if _is_cjk(character):
            cjk_count += 1
        elif ord(character) < 128:
            ascii_count += 1
        else:
            other_count += 1
    estimate = math.ceil(ascii_count / 4) + cjk_count + math.ceil(other_count / 2)
    return max(1, estimate)


class HeuristicTokenEstimator:
    def count_text(self, text: str) -> int:
        return _heuristic_count(text)


class TiktokenEstimator:
    """Optional estimator; tiktoken is imported only when explicitly selected."""

    def __init__(self, *, encoding: str | None = None, model: str | None = None) -> None:
        if bool(encoding) == bool(model):
            raise ValueError("provide exactly one of encoding or model")
        try:
            import tiktoken
        except ImportError as exc:
            raise RuntimeError("tiktoken is not installed") from exc
        self._encoder: Any = (
            tiktoken.get_encoding(encoding)
            if encoding is not None
            else tiktoken.encoding_for_model(model)
        )

    @lru_cache(maxsize=4096)
    def count_text(self, text: str) -> int:
        return max(1, len(self._encoder.encode(text)))
