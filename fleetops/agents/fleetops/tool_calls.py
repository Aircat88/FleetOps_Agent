"""Session-owned ToolCall facts and legal state transitions."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Mapping, Protocol


class ToolCallStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    ERROR = "error"
    INTERRUPTED = "interrupted"
    UNKNOWN = "unknown"


TERMINAL_TOOL_CALL_STATUSES = frozenset(
    {
        ToolCallStatus.COMPLETED,
        ToolCallStatus.ERROR,
        ToolCallStatus.INTERRUPTED,
        ToolCallStatus.UNKNOWN,
    }
)

_TRANSITIONS = {
    ToolCallStatus.PENDING: frozenset(
        {
            ToolCallStatus.RUNNING,
            ToolCallStatus.ERROR,
            ToolCallStatus.INTERRUPTED,
        }
    ),
    ToolCallStatus.RUNNING: TERMINAL_TOOL_CALL_STATUSES,
}


class InvalidToolCallTransition(ValueError):
    pass


class ToolCallTransitionPort(Protocol):
    """Narrow execution-boundary port for the authoritative Session ToolCall."""

    async def mark_tool_call_running(
        self,
        session_id: str,
        source_call_id: str,
        *,
        operation_run_id: str,
        operation_call_id: str,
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
    source_call_id: str
    tool_name: str
    arguments: Mapping[str, Any]
    arguments_digest: str
    status: ToolCallStatus
    effect_kind: str
    dispatch_started: bool
    operation_run_id: str | None
    operation_call_id: str | None
    task_plan_id: str | None
    task_plan_revision: int | None
    action_plan_id: str | None
    action_plan_hash: str | None
    approval_id: str | None
    authorization_id: str | None
    grant_id: str | None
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
        dispatch_started: bool | None = None,
    ) -> ToolCallRecord:
        require_tool_call_transition(self.status, status)
        starting = status is ToolCallStatus.RUNNING
        terminal = status in TERMINAL_TOOL_CALL_STATUSES
        return replace(
            self,
            status=status,
            operation_run_id=(operation_run_id or self.operation_run_id),
            operation_call_id=(operation_call_id or self.operation_call_id),
            result=result,
            error=error,
            artifact_ids=artifact_ids,
            dispatch_started=(
                dispatch_started
                if dispatch_started is not None
                else self.dispatch_started
            ),
            started_at=(now if starting else self.started_at),
            completed_at=(now if terminal else None),
            record_revision=self.record_revision + 1,
        )
