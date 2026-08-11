"""Persistent FleetOps Session, Run, and Message contracts."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Mapping, Protocol

from fleetops.agents.fleetops.tool_calls import ToolCallRecord, ToolCallStatus
from fleetops.application.services.action_plan_service import (
    ActionPlan,
    ApprovalRecord,
    ApprovalSubject,
    ExecutionAuthorization,
)
from fleetops.application.services.approval_service import PersistedApprovalState
from fleetops.agents.fleetops.plan import TaskPlan


class SessionStatus(StrEnum):
    OPEN = "open"
    RUNNING = "running"
    CLOSED = "closed"
    EXPIRED = "expired"
    FAILED = "failed"


class SessionPhase(StrEnum):
    DISCUSSION = "discussion"
    PLANNING = "planning"
    AWAITING_PLAN_APPROVAL = "awaiting_plan_approval"
    EXECUTING = "executing"
    AWAITING_EFFECT_APPROVAL = "awaiting_effect_approval"
    VERIFYING = "verifying"
    AWAITING_USER_INPUT = "awaiting_user_input"


class SessionMode(StrEnum):
    APPROVAL_REQUIRED = "approval_required"
    FULL_AUTO = "full_auto"


class RunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


TERMINAL_RUN_STATUSES = frozenset(
    {RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED, RunStatus.INTERRUPTED}
)


class MessageRole(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class MessageKind(StrEnum):
    TEXT = "text"
    TOOL_CALLS = "tool_calls"
    TOOL_RESULT = "tool_result"
    COMPACTION = "compaction"


def require_utc(value: datetime, field_name: str) -> None:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError(f"{field_name} must be UTC aware")


@dataclass(frozen=True, slots=True)
class SessionUsage:
    total_runs: int = 0
    total_llm_calls: int = 0
    total_tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    llm_latency_ms: int = 0
    tool_latency_ms: int = 0
    estimated_cost: float | None = None

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def __post_init__(self) -> None:
        numeric = (
            self.total_runs,
            self.total_llm_calls,
            self.total_tool_calls,
            self.input_tokens,
            self.output_tokens,
            self.cached_tokens,
            self.llm_latency_ms,
            self.tool_latency_ms,
        )
        if any(value < 0 for value in numeric):
            raise ValueError("Session usage values must not be negative")


@dataclass(frozen=True, slots=True)
class SessionStorageUsage:
    run_count: int = 0
    message_count: int = 0
    tool_call_count: int = 0
    task_plan_count: int = 0
    action_plan_count: int = 0
    artifact_count: int = 0
    artifact_bytes: int = 0


@dataclass(frozen=True, slots=True)
class SessionRecord:
    session_id: str
    actor_id: str
    environment_id: str
    agent_id: str
    agent_version: str
    workflow_id: str
    workflow_version: str
    prompt_version: str
    model_id: str
    tool_names: tuple[str, ...]
    policy_version: str
    status: SessionStatus
    phase: SessionPhase
    mode: SessionMode
    workspace_root: str
    machine_scope: tuple[str, ...]
    scope_revision: int
    config_revision: int
    revision: int
    created_at: datetime
    updated_at: datetime
    expires_at: datetime
    usage: SessionUsage = field(default_factory=SessionUsage)

    def __post_init__(self) -> None:
        scalar = (
            self.session_id,
            self.actor_id,
            self.environment_id,
            self.agent_id,
            self.agent_version,
            self.workflow_id,
            self.workflow_version,
            self.prompt_version,
            self.model_id,
            self.policy_version,
            self.workspace_root,
        )
        if not all(value.strip() for value in scalar):
            raise ValueError("Session identity, snapshot, and workspace must not be blank")
        if self.tool_names != tuple(sorted(set(self.tool_names))):
            raise ValueError("tool_names must be sorted and unique")
        if self.machine_scope != tuple(sorted(set(self.machine_scope))):
            raise ValueError("machine_scope must be sorted and unique")
        if min(self.scope_revision, self.config_revision, self.revision) < 1:
            raise ValueError("Session revisions must be positive")
        for name in ("created_at", "updated_at", "expires_at"):
            require_utc(getattr(self, name), name)


@dataclass(frozen=True, slots=True)
class RunRecord:
    run_id: str
    session_id: str
    trigger: str
    status: RunStatus
    model_id: str
    agent_snapshot: Mapping[str, Any]
    workflow_snapshot: Mapping[str, Any]
    prompt_snapshot: Mapping[str, Any]
    toolset_snapshot: Mapping[str, Any]
    policy_snapshot: Mapping[str, Any]
    started_at: datetime | None
    completed_at: datetime | None
    cancel_reason: str | None = None
    llm_calls: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    llm_latency_ms: int = 0
    tool_latency_ms: int = 0
    estimated_cost: float | None = None


@dataclass(frozen=True, slots=True)
class MessageRecord:
    message_id: str
    session_id: str
    run_id: str | None
    sequence: int
    role: MessageRole
    kind: MessageKind
    content: str | None
    protocol: Mapping[str, Any]
    coverage_start_message_id: str | None
    coverage_end_message_id: str | None
    tail_start_message_id: str | None
    created_at: datetime


class SessionStore(Protocol):
    async def initialize(self) -> None: ...
    async def close(self) -> None: ...
    async def create_session(self, record: SessionRecord) -> None: ...
    async def get_session(self, session_id: str) -> SessionRecord | None: ...
    async def list_sessions(self, actor_id: str | None = None) -> tuple[SessionRecord, ...]: ...
    async def compare_and_set_session(
        self, record: SessionRecord, *, expected_revision: int
    ) -> bool: ...
    async def claim_run(self, record: RunRecord, *, expected_session_revision: int) -> bool: ...
    async def finish_run(self, record: RunRecord) -> bool: ...
    async def get_run(self, run_id: str) -> RunRecord | None: ...
    async def list_runs(self, session_id: str) -> tuple[RunRecord, ...]: ...
    async def append_message(self, record: MessageRecord) -> None: ...
    async def append_assistant_message(
        self, message: MessageRecord, tool_calls: tuple[ToolCallRecord, ...]
    ) -> None: ...
    async def list_messages(self, session_id: str) -> tuple[MessageRecord, ...]: ...
    async def list_tool_calls(self, session_id: str) -> tuple[ToolCallRecord, ...]: ...
    async def get_task_plan(
        self, session_id: str, revision: int | None = None
    ) -> TaskPlan | None: ...
    async def get_task_plan_tool_call(
        self, session_id: str, plan_id: str, revision: int
    ) -> ToolCallRecord | None: ...
    async def transition_tool_call(
        self,
        part_id: str,
        expected_status: ToolCallStatus,
        replacement: ToolCallRecord,
    ) -> bool: ...
    async def save_action_plan(self, plan: ActionPlan) -> None: ...
    async def get_action_plan(
        self, session_id: str, plan_id: str
    ) -> ActionPlan | None: ...
    async def get_action_plan_approval_state(
        self, session_id: str, plan_id: str
    ) -> PersistedApprovalState | None: ...
    async def get_pending_action_plan(
        self, session_id: str
    ) -> tuple[ActionPlan, PersistedApprovalState] | None: ...
    async def save_action_step_subject(
        self, plan: ActionPlan, subject: ApprovalSubject
    ) -> bool: ...
    async def save_action_plan_approval(
        self,
        plan: ActionPlan,
        subject: ApprovalSubject,
        approval: ApprovalRecord,
        authorization: ExecutionAuthorization,
    ) -> bool: ...
    async def save_action_plan_denial(
        self, plan: ActionPlan, approval: ApprovalRecord
    ) -> bool: ...
    async def consume_action_authorization(
        self, plan: ActionPlan, authorization: ExecutionAuthorization
    ) -> bool: ...
    async def get_storage_usage(self, session_id: str) -> SessionStorageUsage: ...
    async def export_session_snapshot(
        self, session_id: str
    ) -> Mapping[str, Any] | None: ...
    async def prepare_session_cleanup(
        self, session_id: str, *, expected_revision: int
    ) -> tuple[str, ...] | None: ...
    async def finalize_session_cleanup(self, session_id: str) -> bool: ...
