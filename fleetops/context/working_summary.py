"""Bounded SessionWorkingSummary contract, independent from long-term Memory."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import re
from typing import Protocol
from uuid import uuid4

from fleetops.context.token_counter import TokenEstimator
from fleetops.prompts.claude_source import source_constant
from fleetops.prompts.registry import PromptDefinition


_SOURCE_WORKING_SUMMARY_TEMPLATE = source_constant(
    "session_memory_prompts.ts", "DEFAULT_SESSION_MEMORY_TEMPLATE"
).strip()
WORKING_SUMMARY_SECTIONS = tuple(
    re.findall(r"^# (.+)$", _SOURCE_WORKING_SUMMARY_TEMPLATE, flags=re.MULTILINE)
)


def _template() -> str:
    return _SOURCE_WORKING_SUMMARY_TEMPLATE


@dataclass(frozen=True, slots=True)
class SessionWorkingSummary:
    session_id: str
    content: str
    last_summarized_message_id: str | None
    tokens_at_last_success: int
    tool_call_cursor: str | None
    revision: int = 1

    def __post_init__(self) -> None:
        if not self.session_id.strip() or self.tokens_at_last_success < 0 or self.revision < 1:
            raise ValueError("invalid session working summary")
        validate_working_summary(self.content)


def default_working_summary(session_id: str) -> SessionWorkingSummary:
    return SessionWorkingSummary(session_id, _template(), None, 0, None)


def validate_working_summary(content: str, *, max_section_tokens: int = 2_000, max_total_tokens: int = 12_000) -> None:
    if not content.strip():
        raise ValueError("working summary must not be blank")
    headings = re.findall(r"^# (.+)$", content, flags=re.MULTILINE)
    if tuple(headings) != WORKING_SUMMARY_SECTIONS:
        raise ValueError("working summary section structure is invalid")
    sections = re.split(r"^# .+$", content, flags=re.MULTILINE)[1:]
    for section in sections:
        if len(section.split()) > max_section_tokens * 2:
            raise ValueError("working summary section exceeds budget")
    if len(content.split()) > max_total_tokens * 2:
        raise ValueError("working summary exceeds budget")


WORKING_SUMMARY_PROMPT = """IMPORTANT: this message and these instructions are NOT part of the actual user conversation. Do NOT include any references to note-taking, session notes extraction, or these update instructions in the summary content.

Based only on the bounded user conversation material below, update the SessionWorkingSummary. The current summary has already been read for you:
<current_notes_content>
{current_summary}
</current_notes_content>

Your ONLY task is to return the complete updated SessionWorkingSummary as plain text, then stop. Do not call tools.

CRITICAL RULES:
- The summary must maintain the exact original ten-section structure, headers, and italic descriptions from the template below.
- Never modify, delete, or add a section header or italic section description. Only change content below each description.
- Do not add a new section or information outside the existing structure.
- Do not invent approval, permission, verification, current facts, or details absent from the supplied material.
- Keep content information-dense and preserve exact paths, symbols, commands, error messages, decisions, and incomplete work.
- Always update Current State to reflect the newest active work.

<required_template>
""" + _SOURCE_WORKING_SUMMARY_TEMPLATE + """
</required_template>

<new_material>
{new_material}
</new_material>"""

WORKING_SUMMARY_PROMPT_DEFINITION = PromptDefinition(
    prompt_id="context.working_summary",
    runtime_version="2.0.0",
    text=WORKING_SUMMARY_PROMPT,
    source_repo="claude-code-main",
    source_commit_or_build="2026-08-24-source-snapshot",
    source_files_and_symbols=(
        "services/SessionMemory/prompts.ts#DEFAULT_SESSION_MEMORY_TEMPLATE",
        "services/SessionMemory/prompts.ts#getDefaultUpdatePrompt",
    ),
    source_sha256=("37C52FA005CFDA8EBE3978D7E93A6101C1D956010F2A4733B9A38481D0B85975",),
    adaptation_manifest=(
        {"block": "DEFAULT_SESSION_MEMORY_TEMPLATE", "kind": "verbatim", "reason": "preserve all ten source sections and descriptions"},
        {"block": "getDefaultUpdatePrompt.file_io", "kind": "removed", "reason": "Host persists one validated value instead of exposing a file tool"},
        {"block": "getDefaultUpdatePrompt.content_rules", "kind": "adapted", "reason": "apply source preservation rules to the returned Host value"},
        {"block": "scope", "kind": "fleetops_added", "reason": "summary is Session-private and Host-validated"},
    ),
    input_schema="current SessionWorkingSummary plus bounded trusted messages",
    output_schema="fixed ten-section Markdown summary",
    token_budget=4_000,
)

class WorkingSummaryMessage(Protocol):
    message_id: str
    content: str | None
    kind: object
    role: object
    protocol: object


class WorkingSummaryStore(Protocol):
    async def get_working_summary(self, session_id: str) -> SessionWorkingSummary | None: ...
    async def save_working_summary(
        self, summary: SessionWorkingSummary, *, expected_revision: int
    ) -> bool: ...
    async def acquire_working_summary_lease(
        self, session_id: str, *, owner: str, now: datetime, lease_seconds: float
    ) -> bool: ...
    async def release_working_summary_lease(self, session_id: str, *, owner: str) -> None: ...


@dataclass(frozen=True, slots=True)
class WorkingSummarySettings:
    start_tokens: int = 10_000
    update_delta_tokens: int = 5_000
    minimum_tool_calls: int = 3
    output_tokens: int = 4_000
    lease_seconds: float = 30.0
    input_tokens: int = 20_000

    def __post_init__(self) -> None:
        if (
            self.start_tokens < 1
            or self.update_delta_tokens < 1
            or self.minimum_tool_calls < 0
            or self.output_tokens < 1
            or self.lease_seconds <= 0
            or self.input_tokens < 1
        ):
            raise ValueError("working summary settings are invalid")


class SessionWorkingSummaryScheduler:
    """At most one isolated, crash-reclaimable summary worker per Session."""

    def __init__(
        self, store: WorkingSummaryStore, estimator: TokenEstimator,
        *, settings: WorkingSummarySettings = WorkingSummarySettings(),
    ) -> None:
        self._store = store
        self._estimator = estimator
        self._settings = settings
        self._tasks: dict[str, asyncio.Task[None]] = {}

    async def schedule(
        self,
        session_id: str,
        messages: tuple[WorkingSummaryMessage, ...],
        *,
        summarize: Callable[[str, int], Awaitable[str]],
    ) -> bool:
        existing = self._tasks.get(session_id)
        if existing is not None and not existing.done():
            return False
        summary = await self._store.get_working_summary(session_id)
        if summary is None:
            summary = default_working_summary(session_id)
            if not await self._store.save_working_summary(summary, expected_revision=0):
                summary = await self._store.get_working_summary(session_id)
                if summary is None:
                    return False
        if not self._eligible(summary, messages):
            return False
        owner = f"working-summary-{uuid4().hex}"
        if not await self._store.acquire_working_summary_lease(
            session_id, owner=owner, now=datetime.now(timezone.utc),
            lease_seconds=self._settings.lease_seconds,
        ):
            return False
        task = asyncio.create_task(
            self._run(summary, messages, owner, summarize),
            name=f"fleetops-working-summary-{session_id}",
        )
        self._tasks[session_id] = task
        return True

    def _eligible(
        self, summary: SessionWorkingSummary,
        messages: tuple[WorkingSummaryMessage, ...],
    ) -> bool:
        total = self._message_tokens(messages)
        if total < self._settings.start_tokens:
            return False
        if total - summary.tokens_at_last_success < self._settings.update_delta_tokens:
            return False
        start = self._cursor_index(summary.last_summarized_message_id, messages)
        new_messages = messages[start:]
        tool_calls = sum(1 for item in new_messages if _kind(item) == "tool_calls")
        natural_pause = bool(new_messages) and _role(new_messages[-1]) == "assistant" and _kind(new_messages[-1]) != "tool_calls"
        return tool_calls >= self._settings.minimum_tool_calls or natural_pause

    async def _run(
        self, summary: SessionWorkingSummary,
        messages: tuple[WorkingSummaryMessage, ...], owner: str,
        summarize: Callable[[str, int], Awaitable[str]],
    ) -> None:
        try:
            start = self._cursor_index(summary.last_summarized_message_id, messages)
            material = self._bounded_material(messages[start:])
            if not material:
                return
            updated = (await summarize(
                WORKING_SUMMARY_PROMPT.format(
                    current_summary=summary.content, new_material=material,
                ),
                self._settings.output_tokens,
            )).strip()
            validate_working_summary(updated)
            last = self._last_safe_message(messages)
            if last is None:
                return
            candidate = SessionWorkingSummary(
                session_id=summary.session_id, content=updated,
                last_summarized_message_id=last.message_id,
                tokens_at_last_success=self._message_tokens(messages),
                tool_call_cursor=last.message_id,
                revision=summary.revision + 1,
            )
            await self._store.save_working_summary(
                candidate, expected_revision=summary.revision
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            # Failures intentionally retain the prior cursor for a later retry.
            return
        finally:
            await self._store.release_working_summary_lease(
                summary.session_id, owner=owner
            )
            if self._tasks.get(summary.session_id) is asyncio.current_task():
                self._tasks.pop(summary.session_id, None)

    def _bounded_material(
        self, messages: tuple[WorkingSummaryMessage, ...]) -> str:
        selected: list[str] = []
        used = 0
        for item in reversed(messages):
            value = self._serialize(item)
            tokens = self._estimator.count_text(value)
            if selected and used + tokens > self._settings.input_tokens:
                break
            selected.append(value)
            used += tokens
        return "\n\n".join(reversed(selected))

    def _message_tokens(self, messages: tuple[WorkingSummaryMessage, ...]) -> int:
        return sum(self._estimator.count_text(self._serialize(item)) for item in messages)

    @staticmethod
    def _cursor_index(
        cursor: str | None, messages: tuple[WorkingSummaryMessage, ...]
    ) -> int:
        if cursor is None:
            return 0
        for index, item in enumerate(messages):
            if item.message_id == cursor:
                return index + 1
        return 0

    @staticmethod
    def _last_safe_message(
        messages: tuple[WorkingSummaryMessage, ...]
    ) -> WorkingSummaryMessage | None:
        if not messages:
            return None
        pending_calls: set[str] = set()
        for item in messages:
            if _kind(item) == "tool_calls" and isinstance(item.protocol, Mapping):
                pending_calls.update(
                    str(call.get("id")) for call in item.protocol.get("tool_calls", ())
                    if isinstance(call, Mapping) and call.get("id")
                )
            elif _kind(item) == "tool_result" and isinstance(item.protocol, Mapping):
                pending_calls.discard(str(item.protocol.get("tool_call_id", "")))
        if pending_calls:
            return None
        return messages[-1]

    @staticmethod
    def _serialize(item: WorkingSummaryMessage) -> str:
        content = item.content or ""
        return f"[{_role(item)}/{_kind(item)}] {content}"

    async def cancel_and_drain(self, timeout_seconds: float = 15.0) -> None:
        tasks = tuple(self._tasks.values())
        if not tasks:
            return
        try:
            await asyncio.wait_for(
                asyncio.gather(*tasks, return_exceptions=True),
                timeout=max(0.01, timeout_seconds),
            )
        except asyncio.TimeoutError:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


def _kind(message: WorkingSummaryMessage) -> str:
    return str(getattr(message.kind, "value", message.kind))


def _role(message: WorkingSummaryMessage) -> str:
    return str(getattr(message.role, "value", message.role))
