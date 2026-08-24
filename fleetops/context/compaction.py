"""LLM-driven persistent compaction without overwriting source messages."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Awaitable, Callable, Mapping, Protocol

from fleetops.context.token_counter import TokenEstimator


COMPACTION_SUMMARY_TEMPLATE = """Output exactly the Markdown structure shown inside <template> and keep the section order unchanged. Do not include the <template> tags in your response.
<template>
## Objective
- [one or two brief sentences describing what the user is trying to accomplish]

## Important Details
- [constraints, decisions and why, exact identifiers, or "(none)"]

## Work State
### Completed
- [finished work and verified facts; otherwise "(none)"]

### Active
- [current work or investigation state; otherwise "(none)"]

### Blocked
- [blockers, failures, or unknowns; otherwise "(none)"]

## Next Move
1. [immediate concrete action, or "(none)"]
2. [next action if known, or "(none)"]

## Relevant Files
- [exact file or directory path and why it matters, or "(none)"]
</template>

Rules:
- Keep every section, even when empty.
- Use terse bullets, not prose paragraphs.
- Preserve exact paths, symbols, commands, error strings, URLs, and identifiers.
- Never invent approval, authorization, execution success, or verification.
- Do not mention compaction or the summary process."""


class CompactionMessage(Protocol):
    message_id: str
    role: object
    kind: object
    content: str | None
    protocol: Mapping[str, object]
    coverage_start_message_id: str | None
    coverage_end_message_id: str | None
    tail_start_message_id: str | None


@dataclass(frozen=True, slots=True)
class CompactionBudget:
    usable_input_tokens: int
    preserve_recent_tokens: int


@dataclass(frozen=True, slots=True)
class CompactionResult:
    summary: str
    coverage_start_message_id: str
    coverage_end_message_id: str
    tail_start_message_id: str
    created: bool = True


def build_compaction_prompt(
    transcript: str,
    *,
    previous_summary: str | None,
    protected_facts: tuple[str, ...],
) -> str:
    instruction = (
        "Update the anchored summary using the conversation history below. Preserve "
        "still-true details, remove stale details, and merge new facts."
        if previous_summary
        else "Create a new anchored summary from the conversation history below."
    )
    sections = [instruction, COMPACTION_SUMMARY_TEMPLATE]
    if previous_summary:
        sections.append(f"<previous-summary>\n{previous_summary}\n</previous-summary>")
    sections.append(f"<conversation>\n{transcript}\n</conversation>")
    if protected_facts:
        sections.append(
            "Protected governance facts are authoritative and must be copied exactly:\n"
            + "\n".join(protected_facts)
        )
    return "\n\n".join(sections)


class ContextCompactor:
    def __init__(
        self,
        estimator: TokenEstimator,
        *,
        max_input_tokens: int,
        trigger_percent: int,
        buffer_tokens: int,
        summary_output_tokens: int,
        preserve_recent_min_tokens: int,
        preserve_recent_max_tokens: int,
        tool_output_max_chars: int,
        tail_turns: int,
    ) -> None:
        if (
            max_input_tokens <= 0
            or not 0 < trigger_percent <= 100
            or buffer_tokens < 0
            or summary_output_tokens <= 0
        ):
            raise ValueError("compaction token limits are invalid")
        if not 0 < preserve_recent_min_tokens <= preserve_recent_max_tokens:
            raise ValueError("preserve-recent token limits are invalid")
        if tail_turns <= 0:
            raise ValueError("compaction tail turns must be positive")
        self._estimator = estimator
        self._max_input_tokens = max_input_tokens
        self._trigger_percent = trigger_percent
        self._buffer_tokens = buffer_tokens
        self._summary_output_tokens = summary_output_tokens
        self._preserve_recent_min_tokens = preserve_recent_min_tokens
        self._preserve_recent_max_tokens = preserve_recent_max_tokens
        self._tool_output_max_chars = tool_output_max_chars
        self._tail_turns = tail_turns

    def budget(
        self,
        *,
        context_window_tokens: int | None,
        max_output_tokens: int | None,
    ) -> CompactionBudget:
        if context_window_tokens is None:
            usable = self._max_input_tokens
        else:
            reserved = max(max_output_tokens or 0, self._buffer_tokens)
            usable = max(0, context_window_tokens - reserved)
        if usable <= self._preserve_recent_min_tokens * 2:
            preserve = max(1, usable // 4)
        else:
            preserve = min(
                self._preserve_recent_max_tokens,
                max(self._preserve_recent_min_tokens, usable // 4),
            )
        return CompactionBudget(usable, preserve)

    def should_compact(
        self,
        token_count: int,
        *,
        context_window_tokens: int | None,
        max_output_tokens: int | None,
    ) -> bool:
        usable = self.budget(
            context_window_tokens=context_window_tokens,
            max_output_tokens=max_output_tokens,
        ).usable_input_tokens
        if usable <= 0:
            return True
        trigger_tokens = (
            usable * self._trigger_percent + 99
        ) // 100
        return token_count >= trigger_tokens

    async def compact(
        self,
        messages: tuple[CompactionMessage, ...],
        *,
        context_window_tokens: int | None,
        max_output_tokens: int | None,
        protected_facts: tuple[str, ...],
        protected_call_ids: tuple[str, ...] = (),
        summarize: Callable[[str, int], Awaitable[str]],
    ) -> CompactionResult | None:
        originals = tuple(item for item in messages if _kind(item) != "compaction")
        if len(originals) < 2:
            return None
        budget = self.budget(
            context_window_tokens=context_window_tokens,
            max_output_tokens=max_output_tokens,
        )
        tail_index = self._tail_index(originals, budget.preserve_recent_tokens)
        if tail_index <= 0:
            return None
        covered = originals[:tail_index]
        tail = originals[tail_index:]
        previous = next(
            (item for item in reversed(messages) if _kind(item) == "compaction"),
            None,
        )
        if previous is not None and previous.coverage_end_message_id == covered[-1].message_id:
            if previous.content:
                return CompactionResult(
                    summary=previous.content,
                    coverage_start_message_id=(
                        previous.coverage_start_message_id or covered[0].message_id
                    ),
                    coverage_end_message_id=covered[-1].message_id,
                    tail_start_message_id=tail[0].message_id,
                    created=False,
                )
            return None

        new_start = 0
        if previous is not None and previous.coverage_end_message_id:
            for index, item in enumerate(originals):
                if item.message_id == previous.coverage_end_message_id:
                    new_start = index + 1
                    break
        transcript = self._serialize(
            originals[new_start:tail_index], frozenset(protected_call_ids)
        )
        if not transcript:
            return None
        prompt = build_compaction_prompt(
            transcript,
            previous_summary=previous.content if previous is not None else None,
            protected_facts=protected_facts,
        )
        summary_tokens = min(
            self._summary_output_tokens,
            max_output_tokens or self._summary_output_tokens,
        )
        summary_context = context_window_tokens or (
            self._max_input_tokens + summary_tokens
        )
        if self._estimator.count_text(prompt) > summary_context - summary_tokens:
            return None
        summary = (await summarize(prompt, summary_tokens)).strip()
        if not summary:
            return None
        missing = tuple(fact for fact in protected_facts if fact not in summary)
        if missing:
            summary += "\n\n## Protected Governance Facts\n" + "\n".join(
                f"- {fact}" for fact in missing
            )
        return CompactionResult(
            summary=summary,
            coverage_start_message_id=(
                previous.coverage_start_message_id
                if previous is not None and previous.coverage_start_message_id
                else covered[0].message_id
            ),
            coverage_end_message_id=covered[-1].message_id,
            tail_start_message_id=tail[0].message_id,
        )

    def _tail_index(
        self, messages: tuple[CompactionMessage, ...], token_budget: int
    ) -> int:
        starts = tuple(
            index
            for index, item in enumerate(messages)
            if str(getattr(item.role, "value", item.role)) == "user"
        )
        if not starts:
            return self._message_tail_index(messages, token_budget)
        turns = tuple(
            (start, starts[index + 1] if index + 1 < len(starts) else len(messages))
            for index, start in enumerate(starts)
        )[-self._tail_turns :]
        total = 0
        start = len(messages) - 1
        for turn_start, turn_end in reversed(turns):
            tokens = sum(
                self._estimator.count_text(self._serialize_one(messages[index], {}))
                for index in range(turn_start, turn_end)
            )
            if total + tokens <= token_budget:
                total += tokens
                start = turn_start
                continue
            remaining = token_budget - total
            for index in range(turn_end - 1, turn_start - 1, -1):
                tokens = self._estimator.count_text(
                    self._serialize_one(messages[index], {})
                )
                if remaining < tokens:
                    break
                remaining -= tokens
                start = index
            break
        return start

    def _message_tail_index(
        self, messages: tuple[CompactionMessage, ...], token_budget: int
    ) -> int:
        total = 0
        start = len(messages) - 1
        for index in range(len(messages) - 1, -1, -1):
            tokens = self._estimator.count_text(
                self._serialize_one(messages[index], {})
            )
            if total and total + tokens > token_budget:
                break
            total += tokens
            start = index
        return start

    def _serialize(
        self,
        messages: tuple[CompactionMessage, ...],
        protected_call_ids: frozenset[str],
    ) -> str:
        call_tools: dict[str, str] = {}
        for item in messages:
            for call in item.protocol.get("tool_calls", ()):
                if isinstance(call, Mapping):
                    call_id = call.get("id")
                    name = call.get("name")
                    if isinstance(call_id, str) and isinstance(name, str):
                        call_tools[call_id] = name
        return "\n\n".join(
            value
            for item in messages
            if (value := self._serialize_one(item, call_tools, protected_call_ids))
        )

    def _serialize_one(
        self,
        item: CompactionMessage,
        call_tools: Mapping[str, str],
        protected_call_ids: frozenset[str] = frozenset(),
    ) -> str:
        role = getattr(item.role, "value", item.role)
        kind = _kind(item)
        content = item.content or ""
        if kind == "tool_result":
            call_id = item.protocol.get("tool_call_id")
            tool_name = call_tools.get(call_id, "unknown") if isinstance(call_id, str) else "unknown"
            if call_id not in protected_call_ids and len(content) > self._tool_output_max_chars:
                content = content[: self._tool_output_max_chars] + "\n[tool output pruned]"
            return f"[{role} tool={tool_name} call={call_id}]: {content}"
        protocol = item.protocol if item.protocol else ""
        return f"[{role}/{kind}]: {content or protocol}"


def _kind(item: CompactionMessage) -> str:
    return str(getattr(item.kind, "value", item.kind))
