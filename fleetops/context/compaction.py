"""Persistent compaction boundaries; original messages remain authoritative."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Awaitable, Callable, Protocol


class CompactionMessage(Protocol):
    message_id: str
    role: object
    kind: object
    content: str | None
    protocol: object


@dataclass(frozen=True, slots=True)
class CompactionResult:
    summary: str
    coverage_start_message_id: str
    coverage_end_message_id: str
    tail_start_message_id: str


class ContextCompactor:
    def __init__(self, *, context_window_tokens: int, output_reserve_tokens: int) -> None:
        if context_window_tokens <= 0 or not 0 < output_reserve_tokens < context_window_tokens:
            raise ValueError("compaction token limits are invalid")
        self.input_budget = context_window_tokens - output_reserve_tokens

    async def compact(
        self,
        messages: tuple[CompactionMessage, ...],
        *,
        tail_count: int,
        protected_facts: tuple[str, ...],
        summarize: Callable[[str], Awaitable[str]],
    ) -> CompactionResult | None:
        if len(messages) <= tail_count or tail_count < 1:
            return None
        covered = messages[:-tail_count]
        tail = messages[-tail_count:]
        transcript = "\n".join(
            f"[{getattr(item.role, 'value', item.role)}/{getattr(item.kind, 'value', item.kind)}] "
            f"{item.content or item.protocol}"
            for item in covered
        )
        prompt = (
            "Summarize the covered conversation as factual state. Preserve goals, decisions, "
            "failures, unresolved questions, and identifiers. Never invent authorization.\n\n"
            + transcript
            + "\n\nProtected governance facts (copy exactly):\n"
            + "\n".join(protected_facts)
        )
        summary = (await summarize(prompt)).strip()
        if not summary:
            return None
        missing = tuple(fact for fact in protected_facts if fact not in summary)
        if missing:
            summary += "\n\nProtected governance facts:\n" + "\n".join(missing)
        return CompactionResult(
            summary=summary,
            coverage_start_message_id=covered[0].message_id,
            coverage_end_message_id=covered[-1].message_id,
            tail_start_message_id=tail[0].message_id,
        )
