"""Session-owned ToolCall facts and compare-and-set transitions."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Mapping, Protocol


class ToolCallStatus(StrEnum):
    PROPOSED = "proposed"
    PREPARING = "preparing"
    AWAITING_INTERACTION = "awaiting_interaction"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"
    DENIED = "denied"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    UNKNOWN = "unknown"

class DispatchPhase(StrEnum):
    NOT_CLAIMED = "not_claimed"
    CLAIMED = "claimed"
    ADAPTER_STARTED = "adapter_started"
    RECEIPT_COMMITTED = "receipt_committed"


TERMINAL_TOOL_CALL_STATUSES = frozenset(
    {
        ToolCallStatus.SUCCEEDED,
        ToolCallStatus.PARTIAL,
        ToolCallStatus.FAILED,
        ToolCallStatus.DENIED,
        ToolCallStatus.CANCELLED,
        ToolCallStatus.INTERRUPTED,
        ToolCallStatus.UNKNOWN,
    }
)

_TRANSITIONS = {
    ToolCallStatus.PROPOSED: frozenset(
        {
            ToolCallStatus.PREPARING,
            ToolCallStatus.FAILED,
            ToolCallStatus.DENIED,
            ToolCallStatus.CANCELLED,
            ToolCallStatus.INTERRUPTED,
        }
    ),
    ToolCallStatus.PREPARING: frozenset(
        {
            ToolCallStatus.AWAITING_INTERACTION,
            ToolCallStatus.RUNNING,
            ToolCallStatus.FAILED,
            ToolCallStatus.DENIED,
            ToolCallStatus.CANCELLED,
            ToolCallStatus.INTERRUPTED,
        }
    ),
    ToolCallStatus.AWAITING_INTERACTION: frozenset(
        {
            ToolCallStatus.RUNNING,
            ToolCallStatus.SUCCEEDED,
            ToolCallStatus.FAILED,
            ToolCallStatus.DENIED,
            ToolCallStatus.CANCELLED,
            ToolCallStatus.INTERRUPTED,
        }
    ),
    ToolCallStatus.RUNNING: TERMINAL_TOOL_CALL_STATUSES,
}


class InvalidToolCallTransition(ValueError):
    pass


class ToolCallTransitionPort(Protocol):
    async def bind_prepared_action(
        self, session_id: str, source_call_id: str, *,
        prepared_action_id: str, prepared_action_hash: str,
    ) -> bool: ...

    async def bind_interaction(
        self, session_id: str, source_call_id: str, *, interaction_id: str,
    ) -> bool: ...

    async def mark_tool_call_running(
        self,
        session_id: str,
        source_call_id: str,
        *,
        operation_run_id: str,
        operation_call_id: str,
        dispatch_token: str,
        grant_id: str | None = None,
        effect_kind: str | None = None,
    ) -> bool: ...

    async def consume_authorization_and_mark_running(
        self,
        session_id: str,
        source_call_id: str,
        *,
        authorization_id: str,
        interaction_id: str,
        prepared_action_id: str,
        prepared_action_hash: str,
        actor_id: str,
        operation_run_id: str,
        operation_call_id: str,
        dispatch_token: str,
    ) -> bool: ...

    async def finish_tool_call(
        self,
        session_id: str,
        source_call_id: str,
        *,
        status: ToolCallStatus,
        result: Mapping[str, Any] | None,
        error: Mapping[str, Any] | None,
        artifact_ids: tuple[str, ...],
    ) -> bool: ...

    async def mark_adapter_started(
        self, session_id: str, source_call_id: str, *, dispatch_token: str
    ) -> bool: ...


def require_tool_call_transition(
    current: ToolCallStatus, replacement: ToolCallStatus
) -> None:
    if replacement not in _TRANSITIONS.get(current, frozenset()):
        raise InvalidToolCallTransition(
            f"illegal ToolCall transition: {current.value} -> {replacement.value}"
        )


@dataclass(frozen=True, slots=True)
class ToolCallRecord:
    part_id: str
    session_id: str
    source_run_id: str
    source_message_id: str
    root_user_message_id: str
    source_call_id: str
    tool_name: str
    arguments: Mapping[str, Any]
    arguments_digest: str
    status: ToolCallStatus
    effect_kind: str
    dispatch_phase: DispatchPhase
    dispatch_token: str | None
    operation_run_id: str | None
    operation_call_id: str | None
    prepared_action_id: str | None
    prepared_action_hash: str | None
    interaction_id: str | None
    approval_id: str | None
    authorization_id: str | None
    grant_id: str | None
    receipt_id: str | None
    verification_fact_ids: tuple[str, ...]
    result: Mapping[str, Any] | None
    error: Mapping[str, Any] | None
    artifact_ids: tuple[str, ...]
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    record_revision: int = 1

    def __post_init__(self) -> None:
        required = (
            self.part_id,
            self.session_id,
            self.source_run_id,
            self.source_message_id,
            self.root_user_message_id,
            self.source_call_id,
            self.tool_name,
            self.arguments_digest,
            self.effect_kind,
        )
        if not all(value.strip() for value in required):
            raise ValueError("ToolCall identity fields must not be blank")
        if len(self.arguments_digest) != 64:
            raise ValueError("arguments_digest must be a sha256 hex digest")
        if self.record_revision < 1:
            raise ValueError("record_revision must be positive")
        if self.dispatch_phase is not DispatchPhase.NOT_CLAIMED and not self.dispatch_token:
            raise ValueError("claimed dispatch requires a dispatch token")
        object.__setattr__(self, "arguments", MappingProxyType(dict(self.arguments)))
        if self.result is not None:
            object.__setattr__(self, "result", MappingProxyType(dict(self.result)))
        if self.error is not None:
            object.__setattr__(self, "error", MappingProxyType(dict(self.error)))

    def transition(
        self,
        status: ToolCallStatus,
        *,
        now: datetime,
        operation_run_id: str | None = None,
        operation_call_id: str | None = None,
        result: Mapping[str, Any] | None = None,
        error: Mapping[str, Any] | None = None,
        artifact_ids: tuple[str, ...] = (),
        dispatch_phase: DispatchPhase | None = None,
        dispatch_token: str | None = None,
        receipt_id: str | None = None,
        verification_fact_ids: tuple[str, ...] = (),
    ) -> "ToolCallRecord":
        require_tool_call_transition(self.status, status)
        starting = status is ToolCallStatus.RUNNING
        terminal = status in TERMINAL_TOOL_CALL_STATUSES
        return replace(
            self,
            status=status,
            operation_run_id=operation_run_id or self.operation_run_id,
            operation_call_id=operation_call_id or self.operation_call_id,
            result=result,
            error=error,
            artifact_ids=artifact_ids,
            dispatch_phase=dispatch_phase or self.dispatch_phase,
            dispatch_token=dispatch_token or self.dispatch_token,
            receipt_id=receipt_id or self.receipt_id,
            verification_fact_ids=verification_fact_ids or self.verification_fact_ids,
            started_at=now if starting else self.started_at,
            completed_at=now if terminal else None,
            record_revision=self.record_revision + 1,
        )
