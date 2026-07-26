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
    plan_id: str
    action_plan_hash: str
    expires_at: str

    def payload(self) -> dict[str, JSONValue]:
        return {
            "plan_id": self.plan_id,
            "action_plan_hash": self.action_plan_hash,
            "expires_at": self.expires_at,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class TurnCompleted(ProductEvent):
    event_type: ClassVar[str] = "turn_completed"
    status: str

    def payload(self) -> dict[str, JSONValue]:
        return {"status": self.status}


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
        if event.type is RuntimeEventType.TOOL_STARTED:
            name = event.payload.get("tool_name")
            return ProgressUpdated(
                **common,
                stage="capability",
                message="正在调用能力",
                capability_name=name if isinstance(name, str) else None,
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
            plan_id = event.payload.get("plan_id")
            action_plan_hash = event.payload.get("action_plan_hash")
            expires_at = event.payload.get("expires_at")
            if not all(isinstance(item, str) for item in (plan_id, action_plan_hash, expires_at)):
                return None
            return ApprovalRequested(
                **common,
                plan_id=plan_id,
                action_plan_hash=action_plan_hash,
                expires_at=expires_at,
            )
        terminal_status = {
            RuntimeEventType.RUN_COMPLETED: "completed",
            RuntimeEventType.RUN_FAILED: "failed",
            RuntimeEventType.RUN_CANCELLED: "cancelled",
            RuntimeEventType.BUDGET_EXCEEDED: "budget_exceeded",
        }.get(event.type)
        if terminal_status is not None:
            return TurnCompleted(**common, status=terminal_status)
        return None
