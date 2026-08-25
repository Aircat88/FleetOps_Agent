"""LLM-driven persistent compaction without overwriting source messages."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Awaitable, Callable, Mapping, Protocol

from fleetops.context.token_counter import TokenEstimator
from fleetops.prompts.claude_source import source_constant
from fleetops.prompts.registry import PromptDefinition


@dataclass(frozen=True, slots=True)
class ContextBudget:
    effective_context_window: int
    auto_compact_threshold: int
    manual_blocking_threshold: int
    max_output_tokens: int

    def __post_init__(self) -> None:
        if not 0 < self.auto_compact_threshold < self.manual_blocking_threshold < self.effective_context_window:
            raise ValueError("context budget thresholds are invalid")


def calculate_context_budget(
    *, provider_context_window: int, model_max_output_tokens: int | None,
    auto_compact_buffer_tokens: int = 13_000,
    manual_blocking_buffer_tokens: int = 3_000,
    summary_reserve_tokens: int = 20_000,
) -> ContextBudget:
    if provider_context_window <= 0:
        raise ValueError("provider context window must be positive")
    output = min(model_max_output_tokens or summary_reserve_tokens, summary_reserve_tokens)
    effective = provider_context_window - output
    # On small models scale safety buffers down before rejecting the run.
    scale = min(1.0, max(0.0, (effective - 256) / max(1, auto_compact_buffer_tokens + manual_blocking_buffer_tokens + 256)))
    auto_buffer = max(1, int(auto_compact_buffer_tokens * scale))
    manual_buffer = max(1, int(manual_blocking_buffer_tokens * scale))
    auto = effective - auto_buffer
    manual = effective - manual_buffer
    if not 0 < auto < manual < effective:
        raise ValueError("context_budget_invalid")
    return ContextBudget(effective, auto, manual, output)


def _compact_source(symbol: str, analysis_symbol: str) -> str:
    return (
        source_constant("compact_prompt.ts", "NO_TOOLS_PREAMBLE")
        + source_constant("compact_prompt.ts", symbol).replace(
            "${" + analysis_symbol + "}",
            source_constant("compact_prompt.ts", analysis_symbol),
        )
        + source_constant("compact_prompt.ts", "NO_TOOLS_TRAILER")
    )


COMPACTION_PROMPT = PromptDefinition(
    prompt_id="context.compaction",
    runtime_version="3.0.0",
    text=_compact_source("BASE_COMPACT_PROMPT", "DETAILED_ANALYSIS_INSTRUCTION_BASE"),
    source_repo="claude-code-main",
    source_commit_or_build="2026-08-24-source-snapshot",
    source_files_and_symbols=(
        "services/compact/prompt.ts#NO_TOOLS_PREAMBLE",
        "services/compact/prompt.ts#DETAILED_ANALYSIS_INSTRUCTION_BASE",
        "services/compact/prompt.ts#BASE_COMPACT_PROMPT",
        "services/compact/prompt.ts#NO_TOOLS_TRAILER",
    ),
    source_sha256=("7E676E4003A0C1DD4C5B3CA9E7FA413DC957BF03E937DA17D2ED900876708C55",),
    adaptation_manifest=(
        {"block": "NO_TOOLS_PREAMBLE", "kind": "verbatim", "reason": "single-turn text-only compaction"},
        {"block": "BASE_COMPACT_PROMPT", "kind": "verbatim", "reason": "original coverage and section contract"},
        {"block": "NO_TOOLS_TRAILER", "kind": "verbatim", "reason": "reject tools in the isolated worker"},
        {"block": "host_context_envelope", "kind": "fleetops_added", "reason": "supply bounded transcript and Host facts"},
    ),
    input_schema="bounded session transcript + protected Host facts",
    output_schema="optional analysis plus nine-section Markdown summary",
    token_budget=20_000,
)


def _compaction_variant(prompt_id: str, symbol: str, analysis_symbol: str) -> PromptDefinition:
    return PromptDefinition(
        prompt_id=prompt_id,
        runtime_version="3.0.0",
        text=_compact_source(symbol, analysis_symbol),
        source_repo=COMPACTION_PROMPT.source_repo,
        source_commit_or_build=COMPACTION_PROMPT.source_commit_or_build,
        source_files_and_symbols=(
            "services/compact/prompt.ts#NO_TOOLS_PREAMBLE",
            f"services/compact/prompt.ts#{analysis_symbol}",
            f"services/compact/prompt.ts#{symbol}",
            "services/compact/prompt.ts#NO_TOOLS_TRAILER",
        ),
        source_sha256=COMPACTION_PROMPT.source_sha256,
        adaptation_manifest=(
            {"block": symbol, "kind": "verbatim", "reason": "Claude source variant"},
            {"block": "host_context_envelope", "kind": "fleetops_added", "reason": "bounded Host inputs"},
        ),
        input_schema=COMPACTION_PROMPT.input_schema,
        output_schema=COMPACTION_PROMPT.output_schema,
        token_budget=20_000,
    )


COMPACTION_PARTIAL_PROMPT = _compaction_variant(
    "context.compaction.partial", "PARTIAL_COMPACT_PROMPT",
    "DETAILED_ANALYSIS_INSTRUCTION_PARTIAL",
)
COMPACTION_UP_TO_PROMPT = _compaction_variant(
    "context.compaction.up_to", "PARTIAL_COMPACT_UP_TO_PROMPT",
    "DETAILED_ANALYSIS_INSTRUCTION_BASE",
)
COMPACTION_CONTINUATION_PROMPT = PromptDefinition(
    prompt_id="context.compaction.continuation",
    runtime_version="3.0.0",
    text="""This session is being continued from a previous conversation that ran out of context. The summary below covers the earlier portion of the conversation.

{{summary}}

Recent messages are preserved verbatim.
Continue the conversation from where it left off without asking the user any further questions. Resume directly; do not acknowledge the summary, recap what was happening, or preface with an announcement.""",
    source_repo=COMPACTION_PROMPT.source_repo,
    source_commit_or_build=COMPACTION_PROMPT.source_commit_or_build,
    source_files_and_symbols=("services/compact/prompt.ts#getCompactUserSummaryMessage",),
    source_sha256=COMPACTION_PROMPT.source_sha256,
    adaptation_manifest=(
        {"block": "continuation_base", "kind": "verbatim", "reason": "resume after context boundary"},
        {"block": "transcript_path", "kind": "removed", "reason": "Host rehydrates authorized references"},
    ),
    input_schema="persisted compaction summary plus Host recovery material",
    output_schema="continuation context message",
    token_budget=1_000,
)

COMPACTION_SECTION_HEADINGS = (
    "1. User Intent", "2. Technical Context", "3. Files and Code",
    "4. Errors and Fixes", "5. Problem-Solving Chain", "6. User Messages",
    "7. Pending Work", "8. Current State", "9. Next Step",
)


class CompactionPromptTooLong(Exception):
    """Signals a provider-reported context overflow during summary generation."""


def truncate_head_for_ptl_retry(
    messages: tuple[CompactionMessage, ...],
) -> tuple[CompactionMessage, ...]:
    """Drop exactly one oldest complete user turn, preserving API message groups."""

    for index, item in enumerate(messages[1:], start=1):
        if str(getattr(item.role, "value", item.role)) == "user":
            return messages[index:]
    return ()


def validate_compaction_summary(content: str) -> bool:
    headings = tuple(re.findall(r"^\s*(\d+\.\s+.+?)\s*:?[\s]*$", content, flags=re.MULTILINE))
    return len(headings) >= 9 and tuple(item.split(".", 1)[0] for item in headings[:9]) == tuple(str(index) for index in range(1, 10))


def format_compaction_summary(content: str) -> str:
    """Discard model scratchpad before a compaction becomes durable context."""

    without_analysis = re.sub(
        r"<analysis>.*?</analysis>", "", content, flags=re.DOTALL | re.IGNORECASE,
    )
    summary = re.search(
        r"<summary>(.*?)</summary>", without_analysis,
        flags=re.DOTALL | re.IGNORECASE,
    )
    return (summary.group(1) if summary is not None else without_analysis).strip()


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
    strategy: str = "llm_claude_snapshot_v3"
    tail_message_count: int = 0
    before_tokens: int = 0
    after_tokens: int = 0
    prompt_id: str = ""
    prompt_runtime_version: str = ""
    prompt_runtime_sha256: str = ""
    ptl_trimmed_message_ids: tuple[str, ...] = ()


def build_compaction_prompt(
    transcript: str,
    *,
    previous_summary: str | None,
    protected_facts: tuple[str, ...],
    mode: str = "full",
) -> str:
    definition = {
        "full": COMPACTION_PROMPT,
        "partial": COMPACTION_PARTIAL_PROMPT,
        "up_to": COMPACTION_UP_TO_PROMPT,
    }.get(mode)
    if definition is None:
        raise ValueError("unknown compaction prompt mode")
    sections = [definition.text]
    if previous_summary:
        sections.append(f"<host_previous_summary>\n{previous_summary}\n</host_previous_summary>")
    sections.append(f"<host_bounded_conversation>\n{transcript}\n</host_bounded_conversation>")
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
                    before_tokens=self._messages_tokens(originals),
                    after_tokens=self._estimator.count_text(previous.content) + self._messages_tokens(tail),
                )
            return None

        new_start = 0
        if previous is not None and previous.coverage_end_message_id:
            for index, item in enumerate(originals):
                if item.message_id == previous.coverage_end_message_id:
                    new_start = index + 1
                    break
        summary_tokens = min(
            self._summary_output_tokens,
            max_output_tokens or self._summary_output_tokens,
        )
        summary_context = context_window_tokens or (
            self._max_input_tokens + summary_tokens
        )
        summarizable = originals[new_start:tail_index]
        omitted: tuple[CompactionMessage, ...] = ()
        ptl_retries = 0
        while True:
            transcript = self._serialize(summarizable, frozenset(protected_call_ids))
            if not transcript:
                return None
            prompt = build_compaction_prompt(
                transcript,
                previous_summary=previous.content if previous is not None else None,
                protected_facts=protected_facts,
            )
            if self._estimator.count_text(prompt) > summary_context - summary_tokens:
                return None
            try:
                summary = format_compaction_summary(
                    await summarize(prompt, summary_tokens)
                )
                break
            except CompactionPromptTooLong:
                ptl_retries += 1
                if ptl_retries > 3:
                    return None
                truncated = truncate_head_for_ptl_retry(summarizable)
                if not truncated:
                    return None
                omitted += summarizable[:len(summarizable) - len(truncated)]
                summarizable = truncated
        if not summary or not validate_compaction_summary(summary):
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
                if not omitted and previous is not None and previous.coverage_start_message_id
                else summarizable[0].message_id
            ),
            coverage_end_message_id=covered[-1].message_id,
            tail_start_message_id=tail[0].message_id,
            before_tokens=self._messages_tokens(originals),
            after_tokens=self._estimator.count_text(summary) + self._messages_tokens(tail),
            prompt_id=COMPACTION_PROMPT.prompt_id,
            prompt_runtime_version=COMPACTION_PROMPT.runtime_version,
            prompt_runtime_sha256=COMPACTION_PROMPT.runtime_sha256,
            ptl_trimmed_message_ids=tuple(item.message_id for item in omitted),
        )

    def compact_with_working_summary(
        self,
        messages: tuple[CompactionMessage, ...],
        *,
        summary: str,
        last_summarized_message_id: str | None,
        context_window_tokens: int | None,
        max_output_tokens: int | None,
    ) -> CompactionResult | None:
        """Use a validated Session summary only when its exact tail fits intact."""
        if not summary.strip() or last_summarized_message_id is None:
            return None
        originals = tuple(item for item in messages if _kind(item) != "compaction")
        boundary = next(
            (
                index for index, item in enumerate(originals)
                if item.message_id == last_summarized_message_id
            ),
            None,
        )
        if boundary is None or boundary >= len(originals) - 1:
            return None
        tail = originals[boundary + 1 :]
        projected_tokens = self._estimator.count_text(summary) + sum(
            self._estimator.count_text(self._serialize_one(item, {}))
            for item in tail
        )
        budget = self.budget(
            context_window_tokens=context_window_tokens,
            max_output_tokens=max_output_tokens,
        )
        if projected_tokens >= budget.usable_input_tokens:
            return None
        return CompactionResult(
            summary=summary,
            coverage_start_message_id=originals[0].message_id,
            coverage_end_message_id=originals[boundary].message_id,
            tail_start_message_id=tail[0].message_id,
            strategy="working_summary_v1",
            tail_message_count=len(tail),
            before_tokens=self._messages_tokens(originals),
            after_tokens=projected_tokens,
        )

    def _messages_tokens(self, messages: tuple[CompactionMessage, ...]) -> int:
        return sum(
            self._estimator.count_text(self._serialize_one(item, {}))
            for item in messages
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
