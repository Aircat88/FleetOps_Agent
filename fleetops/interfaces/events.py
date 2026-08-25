"""Stable, safe product events projected from internal Runtime events."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import ClassVar, Protocol

from fleetops.agent_runtime.events import JSONValue, RuntimeEvent, RuntimeEventType


@dataclass(frozen=True, slots=True, kw_only=True)
class ProductEvent:
    session_id: str
    run_id: str
    sequence: int
    occurred_at: datetime

    event_type: ClassVar[str]

    def __post_init__(self) -> None:
        if not self.session_id or not self.run_id:
            raise ValueError("product event correlation ids must not be empty")
        if self.sequence <= 0:
            raise ValueError("product event sequence must be positive")
        if (
            self.occurred_at.tzinfo is None
            or self.occurred_at.utcoffset() != timedelta(0)
        ):
            raise ValueError("product event timestamp must be UTC aware")

    def to_dict(self) -> dict[str, JSONValue]:
        return {
            "type": self.event_type,
            "session_id": self.session_id,
            "run_id": self.run_id,
            "sequence": self.sequence,
            "occurred_at": self.occurred_at.isoformat(),
            **self.payload(),
        }

    def payload(self) -> dict[str, JSONValue]:
        return {}


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionStateChanged(ProductEvent):
    event_type: ClassVar[str] = "session_state_changed"
    state: str

    def payload(self) -> dict[str, JSONValue]:
        return {"state": self.state}


@dataclass(frozen=True, slots=True, kw_only=True)
class ProgressUpdated(ProductEvent):
    event_type: ClassVar[str] = "progress_updated"
    stage: str
    message: str
    capability_name: str | None = None

    def payload(self) -> dict[str, JSONValue]:
        return {
            "stage": self.stage,
            "message": self.message,
            "capability_name": self.capability_name,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class TextDelta(ProductEvent):
    event_type: ClassVar[str] = "text_delta"
    block_id: str
    text: str

    def payload(self) -> dict[str, JSONValue]:
        return {"block_id": self.block_id, "text": self.text}


@dataclass(frozen=True, slots=True, kw_only=True)
class ReasoningDelta(ProductEvent):
    event_type: ClassVar[str] = "reasoning_delta"
    block_id: str
    text: str

    def payload(self) -> dict[str, JSONValue]:
        return {"block_id": self.block_id, "text": self.text}


@dataclass(frozen=True, slots=True, kw_only=True)
class ReasoningEnded(ProductEvent):
    event_type: ClassVar[str] = "reasoning_end"
    block_id: str

    def payload(self) -> dict[str, JSONValue]:
        return {"block_id": self.block_id}


@dataclass(frozen=True, slots=True, kw_only=True)
class ContextUsageUpdated(ProductEvent):
    """Safe request-size telemetry; deliberately contains no prompt material."""

    event_type: ClassVar[str] = "context_usage_updated"
    llm_call_index: int
    estimated_input_tokens: int
    fixed_tokens: int
    history_tokens: int
    tool_schema_tokens: int
    usable_input_tokens: int | None
    context_window_tokens: int | None
    compaction_applied: bool
    estimate_source: str = "heuristic"

    def payload(self) -> dict[str, JSONValue]:
        return {
            "llm_call_index": self.llm_call_index,
            "estimated_input_tokens": self.estimated_input_tokens,
            "fixed_tokens": self.fixed_tokens,
            "history_tokens": self.history_tokens,
            "tool_schema_tokens": self.tool_schema_tokens,
            "usable_input_tokens": self.usable_input_tokens,
            "context_window_tokens": self.context_window_tokens,
            "compaction_applied": self.compaction_applied,
            "estimate_source": self.estimate_source,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolInputStatus(ProductEvent):
    event_type: ClassVar[str] = "tool_input_status"
    call_id: str
    tool_name: str | None
    status: str

    def payload(self) -> dict[str, JSONValue]:
        return {
            "call_id": self.call_id,
            "tool_name": self.tool_name,
            "status": self.status,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class RetryWaitStarted(ProductEvent):
    event_type: ClassVar[str] = "retry_wait_started"
    category: str
    retry_number: int
    delay_seconds: float

    def payload(self) -> dict[str, JSONValue]:
        return {
            "category": self.category,
            "retry_number": self.retry_number,
            "delay_seconds": self.delay_seconds,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class UserInputRequested(ProductEvent):
    event_type: ClassVar[str] = "user_input_requested"


@dataclass(frozen=True, slots=True, kw_only=True)
class ApprovalRequested(ProductEvent):
    event_type: ClassVar[str] = "approval_requested"
    interaction_id: str
    prepared_action_id: str
    prepared_action_hash: str
    expires_at: str

    def payload(self) -> dict[str, JSONValue]:
        return {
            "interaction_id": self.interaction_id,
            "prepared_action_id": self.prepared_action_id,
            "prepared_action_hash": self.prepared_action_hash,
            "expires_at": self.expires_at,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class ActionProgress(ProductEvent):
    event_type: ClassVar[str] = "action_progress"
    kind: str
    prepared_action_id: str
    batch_id: str | None = None
    step_id: str | None = None
    target_id: str | None = None
    stage: str | None = None
    dispatch_status: str | None = None
    effect_status: str | None = None
    assertion_passed: bool | None = None
    error_code: str | None = None

    def to_dict(self) -> dict[str, JSONValue]:
        value = ProductEvent.to_dict(self)
        value["type"] = self.kind
        return value

    def payload(self) -> dict[str, JSONValue]:
        return {
            "kind": self.kind,
            "prepared_action_id": self.prepared_action_id,
            "batch_id": self.batch_id,
            "step_id": self.step_id,
            "target_id": self.target_id,
            "stage": self.stage,
            "dispatch_status": self.dispatch_status,
            "effect_status": self.effect_status,
            "assertion_passed": self.assertion_passed,
            "error_code": self.error_code,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class CapabilityCompleted(ProductEvent):
    event_type: ClassVar[str] = "capability_completed"
    capability_name: str
    status: str
    call_id: str | None = None
    evidence_refs: tuple[str, ...] = ()

    def payload(self) -> dict[str, JSONValue]:
        return {
            "call_id": self.call_id,
            "capability_name": self.capability_name,
            "status": self.status,
            "evidence_refs": list(self.evidence_refs),
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class TurnCompleted(ProductEvent):
    event_type: ClassVar[str] = "turn_completed"
    status: str

    def payload(self) -> dict[str, JSONValue]:
        return {"status": self.status}


@dataclass(frozen=True, slots=True, kw_only=True)
class MemoryHintCard(ProductEvent):
    """A safe conversational card for an authorized historical hint."""

    event_type: ClassVar[str] = "memory_hint"
    attachment_id: str
    kind: str
    text: str
    citations: tuple[str, ...]

    def payload(self) -> dict[str, JSONValue]:
        return {
            "attachment_id": self.attachment_id,
            "kind": self.kind,
            "text": self.text,
            "citations": list(self.citations),
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class MemoryCandidateCard(ProductEvent):
    event_type: ClassVar[str] = "memory_candidate_proposed"
    candidate_id: str
    title: str
    status: str

    def payload(self) -> dict[str, JSONValue]:
        return {"candidate_id": self.candidate_id, "title": self.title, "status": self.status}


@dataclass(frozen=True, slots=True, kw_only=True)
class MemoryReviewCard(ProductEvent):
    """Safe status card for an independently scheduled memory review."""

    event_type: ClassVar[str] = "memory_review"
    job_id: str
    status: str
    candidate_count: int = 0

    def payload(self) -> dict[str, JSONValue]:
        return {
            "job_id": self.job_id,
            "status": self.status,
            "candidate_count": self.candidate_count,
        }


class ProductEventSink(Protocol):
    async def emit(self, event: ProductEvent) -> None: ...


class RuntimeProductEventProjector:
    """Attach Session correlation while exposing only stable, safe fields."""

    def __init__(self, session_id: str, sink: ProductEventSink) -> None:
        if not session_id:
            raise ValueError("session_id must not be empty")
        self._session_id = session_id
        self._sink = sink

    async def emit(self, event: RuntimeEvent) -> None:
        product_event = self._project(event)
        if product_event is not None:
            await self._sink.emit(product_event)

    def _project(self, event: RuntimeEvent) -> ProductEvent | None:
        common = {
            "session_id": self._session_id,
            "run_id": event.run_id,
            "sequence": event.sequence,
            "occurred_at": event.occurred_at,
        }
        if event.type is RuntimeEventType.RUN_STARTED:
            return SessionStateChanged(**common, state="running")
        if event.type is RuntimeEventType.LLM_STARTED:
            return ProgressUpdated(
                **common,
                stage="model",
                message="正在调用模型",
            )
        if event.type is RuntimeEventType.LLM_TEXT_DELTA:
            block_id = event.payload.get("block_id")
            text = event.payload.get("text")
            if not isinstance(block_id, str) or not isinstance(text, str):
                return None
            return TextDelta(**common, block_id=block_id, text=text)
        if event.type is RuntimeEventType.LLM_REASONING_DELTA:
            block_id = event.payload.get("block_id")
            text = event.payload.get("text")
            if not isinstance(block_id, str) or not isinstance(text, str):
                return None
            return ReasoningDelta(**common, block_id=block_id, text=text)
        if event.type is RuntimeEventType.LLM_REASONING_END:
            block_id = event.payload.get("block_id")
            if not isinstance(block_id, str):
                return None
            return ReasoningEnded(**common, block_id=block_id)
        if event.type is RuntimeEventType.CONTEXT_USAGE_UPDATED:
            required_ints = (
                "llm_call_index", "estimated_input_tokens", "fixed_tokens",
                "history_tokens", "tool_schema_tokens",
            )
            values = {name: event.payload.get(name) for name in required_ints}
            if not all(isinstance(value, int) and value >= 0 for value in values.values()):
                return None
            usable = event.payload.get("usable_input_tokens")
            window = event.payload.get("context_window_tokens")
            if usable is not None and (not isinstance(usable, int) or usable < 0):
                return None
            if window is not None and (not isinstance(window, int) or window <= 0):
                return None
            return ContextUsageUpdated(
                **common, **values,
                usable_input_tokens=usable,
                context_window_tokens=window,
                compaction_applied=bool(event.payload.get("compaction_applied", False)),
            )
        if event.type is RuntimeEventType.CONTEXT_CONTRIBUTION:
            attachment_id = event.payload.get("attachment_id")
            kind = event.payload.get("kind")
            text = event.payload.get("text")
            citations = event.payload.get("citations")
            if not all(isinstance(item, str) for item in (attachment_id, kind, text)):
                return None
            if not kind.startswith("historical_memory"):
                return None
            return MemoryHintCard(
                **common, attachment_id=attachment_id, kind=kind,
                text=text[:2048],
                citations=tuple(item for item in citations if isinstance(item, str)) if isinstance(citations, list) else (),
            )
        if event.type is RuntimeEventType.MEMORY_CANDIDATE_PROPOSED:
            candidate_id = event.payload.get("candidate_id")
            title = event.payload.get("title")
            status = event.payload.get("status")
            if not all(isinstance(item, str) for item in (candidate_id, title, status)):
                return None
            return MemoryCandidateCard(
                **common, candidate_id=candidate_id, title=title[:256], status=status,
            )
        if event.type is RuntimeEventType.MEMORY_REVIEW:
            job_id = event.payload.get("job_id")
            status = event.payload.get("status")
            count = event.payload.get("candidate_count", 0)
            if (
                not isinstance(job_id, str) or not isinstance(status, str)
                or not isinstance(count, int) or count < 0
            ):
                return None
            return MemoryReviewCard(
                **common, job_id=job_id, status=status, candidate_count=count,
            )
        if event.type in {
            RuntimeEventType.LLM_TOOL_INPUT_STARTED,
            RuntimeEventType.LLM_TOOL_INPUT_COMPLETED,
        }:
            call_id = event.payload.get("call_id")
            name = event.payload.get("tool_name")
            if not isinstance(call_id, str):
                return None
            return ToolInputStatus(
                **common,
                call_id=call_id,
                tool_name=name if isinstance(name, str) else None,
                status=(
                    "collecting"
                    if event.type is RuntimeEventType.LLM_TOOL_INPUT_STARTED
                    else "ready"
                ),
            )
        if event.type is RuntimeEventType.TOOL_STARTED:
            name = event.payload.get("tool_name")
            return ProgressUpdated(
                **common,
                stage="capability",
                message="正在调用能力",
                capability_name=name if isinstance(name, str) else None,
            )
        if event.type is RuntimeEventType.TOOL_COMPLETED:
            call_id = event.payload.get("call_id")
            name = event.payload.get("tool_name")
            status = event.payload.get("status")
            refs = event.payload.get("evidence_refs", [])
            if not isinstance(name, str) or not isinstance(status, str):
                return None
            if not isinstance(refs, list) or not all(isinstance(item, str) for item in refs):
                refs = []
            return CapabilityCompleted(
                **common,
                call_id=call_id if isinstance(call_id, str) else None,
                capability_name=name,
                status=status,
                evidence_refs=tuple(refs),
            )
        if event.type is RuntimeEventType.LLM_RETRY_WAIT_STARTED:
            category = event.payload.get("category")
            retry_number = event.payload.get("retry_number")
            delay = event.payload.get("delay_seconds")
            if not isinstance(category, str) or not isinstance(retry_number, int):
                return None
            if not isinstance(delay, (int, float)):
                return None
            return RetryWaitStarted(
                **common,
                category=category,
                retry_number=retry_number,
                delay_seconds=float(delay),
            )
        if event.type is RuntimeEventType.USER_INPUT_REQUESTED:
            return UserInputRequested(**common)
        if event.type is RuntimeEventType.APPROVAL_REQUESTED:
            interaction_id = event.payload.get("interaction_id")
            prepared_action_id = event.payload.get("prepared_action_id")
            prepared_action_hash = event.payload.get("prepared_action_hash")
            expires_at = event.payload.get("expires_at")
            if not all(isinstance(item, str) for item in (
                interaction_id, prepared_action_id, prepared_action_hash, expires_at
            )):
                return None
            return ApprovalRequested(
                **common,
                interaction_id=interaction_id,
                prepared_action_id=prepared_action_id,
                prepared_action_hash=prepared_action_hash,
                expires_at=expires_at,
            )
        action_types = {
            RuntimeEventType.ACTION_EXECUTION_STARTED,
            RuntimeEventType.ACTION_STEP_STARTED,
            RuntimeEventType.ACTION_STEP_COMPLETED,
            RuntimeEventType.ACTION_VERIFICATION_COMPLETED,
            RuntimeEventType.ACTION_EXECUTION_STOPPED,
        }
        if event.type in action_types:
            prepared_action_id = event.payload.get("prepared_action_id")
            if not isinstance(prepared_action_id, str):
                return None
            safe: dict[str, str | bool | None] = {}
            for name in (
                "batch_id", "step_id", "target_id", "stage",
                "dispatch_status", "effect_status", "error_code",
            ):
                value = event.payload.get(name)
                safe[name] = value if isinstance(value, str) else None
            assertion = event.payload.get("assertion_passed")
            return ActionProgress(
                **common,
                kind=event.type.value,
                prepared_action_id=prepared_action_id,
                **safe,
                assertion_passed=assertion if isinstance(assertion, bool) else None,
            )
        terminal_status = {
            RuntimeEventType.RUN_COMPLETED: "completed",
            RuntimeEventType.RUN_FAILED: "failed",
            RuntimeEventType.RUN_CANCELLED: "cancelled",
            RuntimeEventType.BUDGET_EXCEEDED: "budget_exceeded",
            RuntimeEventType.DEADLINE_INSUFFICIENT: "deadline_insufficient",
            RuntimeEventType.MODEL_RETRY_EXHAUSTED: "model_retry_exhausted",
            RuntimeEventType.MODEL_REQUEST_REJECTED: "model_request_rejected",
        }.get(event.type)
        if terminal_status is not None:
            return TurnCompleted(**common, status=terminal_status)
        return None
