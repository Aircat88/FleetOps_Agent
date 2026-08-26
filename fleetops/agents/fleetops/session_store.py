"""Persistent FleetOps Session, Run, and Message contracts."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Mapping, Protocol

from fleetops.agents.fleetops.tool_calls import ToolCallRecord, ToolCallStatus
from fleetops.agents.fleetops.plan import (
    PersistedTaskRecord,
    TaskRecordPersistence,
    UpdateTaskRecordInput,
)
from fleetops.application.services.interaction_service import InteractionRequest
from fleetops.application.services.prepared_action_service import (
    GovernanceDecision,
    PreparedAction,
    ReusableGrant,
    SingleUseAuthorization,
)
from fleetops.application.services.verification_service import VerificationFact
from fleetops.application.ports.artifact import ArtifactMetadata
from fleetops.tools.core.types import ToolReceipt
from fleetops.application.ports.project import ProjectStore
from fleetops.agent_runtime.events import RuntimeEvent, RuntimeEventDelivery
from fleetops.context.working_summary import SessionWorkingSummary


class SessionStatus(StrEnum):
    OPEN = "open"
    RUNNING = "running"
    CLOSED = "closed"
    EXPIRED = "expired"
    FAILED = "failed"
    HISTORICAL = "historical"


class SessionPhase(StrEnum):
    DISCUSSION = "discussion"
    PLANNING = "planning"
    EXECUTING = "executing"
    AWAITING_INTERACTION = "awaiting_interaction"
    VERIFYING = "verifying"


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
    usage_complete: bool = True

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
    legacy_task_plan_count: int = 0
    legacy_action_plan_count: int = 0
    prepared_action_count: int = 0
    interaction_count: int = 0
    task_record_count: int = 0
    artifact_count: int = 0
    artifact_bytes: int = 0
    attachment_count: int = 0
    attachment_bytes: int = 0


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
    project_id: str
    usage: SessionUsage = field(default_factory=SessionUsage)
    disabled_plugin_ids: tuple[str, ...] = ()
    compaction_failure_count: int = 0
    auto_compaction_circuit_open: bool = False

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
        if not self.project_id.strip():
            raise ValueError("project_id must not be blank")
        if self.disabled_plugin_ids != tuple(sorted(set(self.disabled_plugin_ids))):
            raise ValueError("disabled_plugin_ids must be sorted and unique")
        if self.compaction_failure_count < 0:
            raise ValueError("compaction_failure_count must not be negative")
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
    usage_reported: bool = False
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


@dataclass(frozen=True, slots=True)
class ContextCompactionRecord:
    """Replay-safe metadata for one request-context replacement."""

    compaction_id: str
    session_id: str
    run_id: str | None
    message_id: str
    strategy: str
    trigger: str
    coverage_start_message_id: str
    coverage_end_message_id: str
    tail_start_message_id: str
    before_tokens: int
    after_tokens: int
    recovery_material: tuple[str, ...]
    failure_reason: str | None
    created_at: datetime
    prompt_id: str = ""
    prompt_runtime_version: str = ""
    prompt_runtime_sha256: str = ""

    def __post_init__(self) -> None:
        if not all(value.strip() for value in (
            self.compaction_id, self.session_id, self.message_id, self.strategy,
            self.trigger, self.coverage_start_message_id,
            self.coverage_end_message_id, self.tail_start_message_id,
        )):
            raise ValueError("context compaction identity must not be blank")
        if self.before_tokens < 0 or self.after_tokens < 0:
            raise ValueError("context compaction token counts must not be negative")
        require_utc(self.created_at, "created_at")


class SessionStore(TaskRecordPersistence, ProjectStore, Protocol):
    async def initialize(self) -> None: ...
    async def close(self) -> None: ...
    async def create_session(self, record: SessionRecord) -> None: ...
    async def get_session(self, session_id: str) -> SessionRecord | None: ...
    async def list_sessions(self, actor_id: str | None = None) -> tuple[SessionRecord, ...]: ...
    async def compare_and_set_session(
        self, record: SessionRecord, *, expected_revision: int
    ) -> bool: ...
    async def reopen_expired_session(
        self,
        session_id: str,
        *,
        actor_id: str,
        expected_revision: int,
        now: datetime,
        expires_at: datetime,
    ) -> SessionRecord | None: ...
    async def recover_orphaned_runs(self) -> tuple[ToolCallRecord, ...]: ...
    async def claim_run(self, record: RunRecord, *, expected_session_revision: int) -> bool: ...
    async def claim_run_with_skill_snapshot(
        self,
        record: RunRecord,
        *,
        expected_session_revision: int,
        user_message: MessageRecord | None,
        project_id: str,
        selected_skill_ids: tuple[str, ...] = (),
        attachment_ids: tuple[str, ...] = (),
        actor_id: str | None = None,
    ) -> bool: ...
    async def finish_run(self, record: RunRecord) -> bool: ...
    async def cancel_run_with_interaction_cleanup(
        self, session_id: str, run_id: str, actor_id: str,
        reason: str = "user_requested",
    ) -> bool: ...
    async def get_run(self, run_id: str) -> RunRecord | None: ...
    async def list_runs(self, session_id: str) -> tuple[RunRecord, ...]: ...
    async def append_message(self, record: MessageRecord) -> None: ...
    async def append_assistant_message(
        self, message: MessageRecord, tool_calls: tuple[ToolCallRecord, ...]
    ) -> None: ...
    async def list_messages(self, session_id: str) -> tuple[MessageRecord, ...]: ...
    async def get_working_summary(
        self, session_id: str
    ) -> SessionWorkingSummary | None: ...
    async def save_working_summary(
        self, summary: SessionWorkingSummary, *, expected_revision: int
    ) -> bool: ...
    async def acquire_working_summary_lease(
        self, session_id: str, *, owner: str, now: datetime, lease_seconds: float
    ) -> bool: ...
    async def release_working_summary_lease(self, session_id: str, *, owner: str) -> None: ...
    async def append_context_compaction(self, record: ContextCompactionRecord) -> None: ...
    async def list_context_compactions(
        self, session_id: str
    ) -> tuple[ContextCompactionRecord, ...]: ...
    async def append_runtime_event(
        self, event: RuntimeEvent, *, subscription_ids: tuple[str, ...]
    ) -> None: ...
    async def claim_runtime_event_deliveries(
        self, *, owner: str, now: datetime, lease_seconds: float, limit: int
    ) -> tuple[RuntimeEventDelivery, ...]: ...
    async def acknowledge_runtime_event_delivery(
        self, delivery: RuntimeEventDelivery, *, owner: str, now: datetime
    ) -> bool: ...
    async def retry_runtime_event_delivery(
        self, delivery: RuntimeEventDelivery, *, owner: str, now: datetime,
        retry_after_seconds: float, max_attempts: int,
    ) -> bool: ...
    async def list_message_attachments(self, session_id: str) -> Mapping[str, tuple[Mapping[str, object], ...]]: ...
    async def list_run_attachment_snapshots(self, run_id: str) -> tuple[Mapping[str, Any], ...]: ...
    async def update_run_attachment_snapshot(
        self,
        run_id: str,
        attachment_id: str,
        *,
        resolver_plan: str,
        visibility: str,
        provider_transport: str | None,
        prepared_sha256: str | None,
        derivative_id: str | None,
        result_code: str | None,
        prepared_at: datetime | None,
        model_capability_snapshot: Mapping[str, Any] | None = None,
    ) -> bool: ...
    async def list_tool_calls(self, session_id: str) -> tuple[ToolCallRecord, ...]: ...
    async def list_verification_facts(
        self, session_id: str
    ) -> tuple[VerificationFact, ...]: ...
    async def list_artifacts(self, session_id: str) -> tuple[ArtifactMetadata, ...]: ...
    async def update_task_record(
        self,
        session_id: str,
        root_user_message_id: str,
        content: UpdateTaskRecordInput,
    ) -> PersistedTaskRecord: ...
    async def get_latest_task_record(
        self, session_id: str, root_user_message_id: str
    ) -> PersistedTaskRecord | None: ...
    async def transition_tool_call(
        self,
        part_id: str,
        expected_status: ToolCallStatus,
        replacement: ToolCallRecord,
    ) -> bool: ...
    async def save_prepared_action(self, action: PreparedAction) -> None: ...
    async def prepare_effect_tool_call(
        self,
        session_id: str,
        source_call_id: str,
        *,
        action: PreparedAction,
        decision: GovernanceDecision,
    ) -> bool: ...
    async def get_prepared_action(self, action_id: str) -> PreparedAction | None: ...
    async def save_governance_decision(
        self, session_id: str, decision: GovernanceDecision
    ) -> None: ...
    async def save_authorization(
        self, authorization: SingleUseAuthorization
    ) -> None: ...
    async def save_reusable_grant(self, grant: ReusableGrant) -> None: ...
    async def list_reusable_grants(self, session_id: str) -> tuple[ReusableGrant, ...]: ...
    async def revoke_reusable_grants(
        self, session_id: str, *, revoked_at: datetime
    ) -> int: ...
    async def save_interaction(self, request: InteractionRequest) -> None: ...
    async def get_interaction(self, interaction_id: str) -> InteractionRequest | None: ...
    async def get_pending_interaction(self, session_id: str) -> InteractionRequest | None: ...
    async def list_interactions(self, session_id: str) -> tuple[InteractionRequest, ...]: ...
    async def compare_and_set_interaction(
        self, replacement: InteractionRequest, *, expected_record_revision: int
    ) -> bool: ...
    async def save_verification_fact(
        self, session_id: str, fact: VerificationFact
    ) -> None: ...
    async def finalize_effect_tool_call(
        self,
        session_id: str,
        source_call_id: str,
        *,
        status: ToolCallStatus,
        result: Mapping[str, Any] | None,
        error: Mapping[str, Any] | None,
        artifact_ids: tuple[str, ...],
        receipt: ToolReceipt,
        verification_fact: VerificationFact,
    ) -> bool: ...
    async def get_storage_usage(self, session_id: str) -> SessionStorageUsage: ...
    async def export_session_snapshot(
        self, session_id: str
    ) -> Mapping[str, Any] | None: ...
    async def prepare_session_cleanup(
        self, session_id: str, *, expected_revision: int
    ) -> tuple[str, ...] | None: ...
    async def finalize_session_cleanup(self, session_id: str) -> bool: ...
