"""The single Runtime event stream.

Adapted from internal reference:
design_guidelines/参考代码/hello_agents/core/lifecycle.py.
FleetOps changes: per-run sequence, UTC timestamps, JSON-only payloads, and no
Agent-algorithm-specific event types.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import StrEnum
import json
from typing import Protocol, TypeAlias

JSONScalar: TypeAlias = str | int | float | bool | None
JSONValue: TypeAlias = JSONScalar | list["JSONValue"] | dict[str, "JSONValue"]


class RuntimeEventType(StrEnum):
    RUN_STARTED = "run_started"
    RUN_COMPLETED = "run_completed"
    RUN_FAILED = "run_failed"
    RUN_CANCELLED = "run_cancelled"
    BUDGET_EXCEEDED = "budget_exceeded"
    DEADLINE_INSUFFICIENT = "deadline_insufficient"
    MODEL_RETRY_EXHAUSTED = "model_retry_exhausted"
    MODEL_REQUEST_REJECTED = "model_request_rejected"
    USER_INPUT_REQUESTED = "user_input_requested"
    APPROVAL_REQUESTED = "approval_requested"
    ACTION_EXECUTION_STARTED = "action_execution_started"
    ACTION_STEP_STARTED = "action_step_started"
    ACTION_STEP_COMPLETED = "action_step_completed"
    ACTION_VERIFICATION_COMPLETED = "action_verification_completed"
    ACTION_EXECUTION_STOPPED = "action_execution_stopped"
    NODE_STARTED = "node_started"
    NODE_COMPLETED = "node_completed"
    LLM_STARTED = "llm_started"
    LLM_TEXT_DELTA = "llm_text_delta"
    LLM_REASONING_DELTA = "llm_reasoning_delta"
    LLM_REASONING_END = "llm_reasoning_end"
    LLM_REASONING_SUMMARY = "llm_reasoning_summary"
    LLM_TOOL_INPUT_STARTED = "llm_tool_input_started"
    LLM_TOOL_INPUT_COMPLETED = "llm_tool_input_completed"
    LLM_COMPLETED = "llm_completed"
    LLM_FAILED = "llm_failed"
    LLM_RETRY_WAIT_STARTED = "llm_retry_wait_started"
    TOOL_PROPOSED = "tool_proposed"
    TOOL_STARTED = "tool_started"
    TOOL_COMPLETED = "tool_completed"
    TOOL_DENIED = "tool_denied"
    TOOL_STALLED = "tool_stalled"
    TOOL_PREPARATION_FAILED = "tool_preparation_failed"
    CONTEXT_PACKET_DROPPED = "context_packet_dropped"
    CONTEXT_PROTOCOL_REPAIRED = "context_protocol_repaired"
    CONTEXT_USAGE_UPDATED = "context_usage_updated"
    ATTACHMENT_PREPARED = "attachment_prepared"
    ATTACHMENT_REJECTED = "attachment_rejected"
    PROVIDER_ATTACHMENT_LOWERED = "provider_attachment_lowered"
    AGENT_TURN_COMPLETED = "agent_turn_completed"
    CONTEXT_COMPACTED = "context_compacted"
    CONTEXT_COMPACTION_FAILED = "context_compaction_failed"
    CONTEXT_CONTRIBUTION = "context_contribution"
    MEMORY_HINT = "memory_hint"
    MEMORY_REVIEW = "memory_review"
    MEMORY_CANDIDATE_PROPOSED = "memory_candidate_proposed"


@dataclass(frozen=True, slots=True)
class RuntimeEvent:
    type: RuntimeEventType
    run_id: str
    sequence: int
    occurred_at: datetime
    payload: Mapping[str, JSONValue]

    def __post_init__(self) -> None:
        if self.sequence <= 0:
            raise ValueError("event sequence must be positive")
        if self.occurred_at.tzinfo is None or self.occurred_at.utcoffset() != timedelta(0):
            raise ValueError("event timestamp must be UTC aware")
        try:
            json.dumps(self.to_dict(), ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise ValueError("event payload must be JSON serializable") from exc

    def to_dict(self) -> dict[str, JSONValue]:
        return {
            "type": self.type.value,
            "run_id": self.run_id,
            "sequence": self.sequence,
            "occurred_at": self.occurred_at.isoformat(),
            "payload": dict(self.payload),
        }


@dataclass(frozen=True, slots=True)
class RuntimeEventDelivery:
    """A durable, subscriber-specific delivery lease for one RuntimeEvent."""

    event: RuntimeEvent
    subscription_id: str
    attempts: int

    def __post_init__(self) -> None:
        if not self.subscription_id.strip() or self.attempts < 0:
            raise ValueError("runtime event delivery is invalid")


class EventSink(Protocol):
    async def emit(self, event: RuntimeEvent) -> None: ...


class EventEmitter:
    def __init__(self, run_id: str, sink: EventSink) -> None:
        self._run_id = run_id
        self._sink = sink
        self._sequence = 0
        self._lock = asyncio.Lock()

    @property
    def run_id(self) -> str:
        return self._run_id

    async def emit(
        self,
        event_type: RuntimeEventType,
        payload: Mapping[str, JSONValue] | None = None,
    ) -> RuntimeEvent:
        async with self._lock:
            self._sequence += 1
            event = RuntimeEvent(
                type=event_type,
                run_id=self._run_id,
                sequence=self._sequence,
                occurred_at=datetime.now(timezone.utc),
                payload=dict(payload or {}),
            )
            await self._sink.emit(event)
            return event


class CompositeEventSink:
    def __init__(self, sinks: Sequence[EventSink]) -> None:
        self._sinks = tuple(sinks)

    async def emit(self, event: RuntimeEvent) -> None:
        for sink in self._sinks:
            await sink.emit(event)
