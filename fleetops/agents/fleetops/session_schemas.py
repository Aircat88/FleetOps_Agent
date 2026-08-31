"""FleetOps Session client contracts and stable errors."""

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from fleetops.agents.fleetops.schemas import FleetOpsResponse
from fleetops.agents.fleetops.session_store import SessionStatus, SessionUsage
from fleetops.application.services.interaction_service import InteractionRequest


class SessionErrorCode(StrEnum):
    NOT_FOUND = "session_not_found"
    ACTOR_MISMATCH = "session_actor_mismatch"
    ENVIRONMENT_MISMATCH = "session_environment_mismatch"
    STALE_REVISION = "stale_session_revision"
    BUSY = "session_busy"
    CLOSED = "session_closed"
    EXPIRED = "session_expired"
    STATE_MISSING = "session_state_missing"
    RUN_FAILED = "run_failed"
    APPROVAL_REQUIRED = "session_approval_required"
    APPROVAL_MISMATCH = "session_approval_mismatch"
    UNAVAILABLE = "application_shutting_down"
    NO_ACTIVE_RUN = "no_active_run"
    MODEL_UNAVAILABLE = "session_model_unavailable"
    MODEL_CONFIGURATION_REQUIRED = "model_configuration_required"
    APPROVAL_ACTION_INVALIDATED = "approval_action_invalidated"
    INTERACTION_CANCELLED = "interaction_cancelled"
    ATTACHMENT_UNSUPPORTED = "attachment_unsupported"
    ATTACHMENT_PREPARATION_FAILED = "attachment_preparation_failed"
    SELECTED_SKILL_INVALID = "selected_skill_invalid"
    SELECTED_SKILL_LIMIT_EXCEEDED = "selected_skill_limit_exceeded"
    PROJECT_NOT_FOUND = "project_not_found"
    PROJECT_ARCHIVED = "project_archived"
    SERVER_SCOPE_DENIED = "session_server_scope_denied"
    HISTORICAL = "session_historical_read_only"


_SAFE_ERROR_MESSAGES = {
    SessionErrorCode.NOT_FOUND: "Session was not found",
    SessionErrorCode.ACTOR_MISMATCH: "Session actor does not match",
    SessionErrorCode.ENVIRONMENT_MISMATCH: "Session environment does not match",
    SessionErrorCode.STALE_REVISION: "Session revision is stale",
    SessionErrorCode.BUSY: "Session already has an active run",
    SessionErrorCode.CLOSED: "Session is closed",
    SessionErrorCode.EXPIRED: "Session has expired",
    SessionErrorCode.STATE_MISSING: "Session state is unavailable",
    SessionErrorCode.RUN_FAILED: "This run did not complete; the Session is ready to continue",
    SessionErrorCode.APPROVAL_REQUIRED: "Session is waiting for typed approval",
    SessionErrorCode.APPROVAL_MISMATCH: "Approval does not match the pending action plan",
    SessionErrorCode.UNAVAILABLE: "Application is shutting down",
    SessionErrorCode.NO_ACTIVE_RUN: "Session has no active run",
    SessionErrorCode.MODEL_UNAVAILABLE: "Requested model is unavailable",
    SessionErrorCode.MODEL_CONFIGURATION_REQUIRED: "A model provider must be configured before creating or running a Session",
    SessionErrorCode.APPROVAL_ACTION_INVALIDATED: "The action, target, Tool, or policy changed; prepare and approve it again",
    SessionErrorCode.INTERACTION_CANCELLED: "This interaction was cancelled; submit a new message",
    SessionErrorCode.ATTACHMENT_UNSUPPORTED: "The selected model does not support this attachment",
    SessionErrorCode.ATTACHMENT_PREPARATION_FAILED: "Attachment preparation failed; the model request was not started",
    SessionErrorCode.SELECTED_SKILL_INVALID: "Selected Skill is not available in this workspace",
    SessionErrorCode.SELECTED_SKILL_LIMIT_EXCEEDED: "At most five Skills can be selected per message",
    SessionErrorCode.PROJECT_NOT_FOUND: "Project was not found",
    SessionErrorCode.PROJECT_ARCHIVED: "Archived projects cannot run new work",
    SessionErrorCode.SERVER_SCOPE_DENIED: "The requested servers are not available to this Session",
    SessionErrorCode.HISTORICAL: "This legacy Session is read-only after the Phase 10 upgrade",
}


class SessionServiceError(RuntimeError):
    def __init__(self, code: SessionErrorCode) -> None:
        self.code = code
        super().__init__(_SAFE_ERROR_MESSAGES[code])


class RunPresentation(BaseModel):
    """Read-only facts for one committed Run, distinct from the semantic answer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str = Field(min_length=1)
    status: Literal["completed", "partial", "failed", "cancelled", "interrupted"]
    started_at: datetime | None = None
    completed_at: datetime | None = None
    duration_ms: int | None = Field(default=None, ge=0)
    llm_calls: int = Field(ge=0)
    tool_calls: int = Field(ge=0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    cached_tokens: int = Field(ge=0)
    llm_latency_ms: int = Field(ge=0)
    tool_latency_ms: int = Field(ge=0)
    estimated_cost: float | None = None
    usage_reported: bool = False


class SessionTurnResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    session_id: str = Field(min_length=1)
    revision: int = Field(ge=1)
    run_id: str = Field(min_length=1)
    session_status: SessionStatus
    response: FleetOpsResponse
    run: RunPresentation


class SessionCompactionResult(BaseModel):
    """Result of an explicit context-compaction Run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    session_id: str = Field(min_length=1)
    revision: int = Field(ge=1)
    run_id: str = Field(min_length=1)
    compacted: bool
    run: RunPresentation


class SessionCancelResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    session_id: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    cancelled: bool = True


class SessionMetadata(BaseModel):
    """Safe client view; the FleetOpsAgentState is intentionally absent."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    session_id: str = Field(min_length=1)
    project_id: str = Field(min_length=1)
    actor_id: str = Field(min_length=1)
    environment_id: str = Field(min_length=1)
    agent_id: str = Field(min_length=1)
    agent_version: str = Field(min_length=1)
    workflow_id: str = Field(min_length=1)
    workflow_version: str = Field(min_length=1)
    prompt_version: str = Field(min_length=1)
    model_id: str = Field(min_length=1)
    tool_names: tuple[str, ...]
    policy_version: str = Field(min_length=1)
    status: SessionStatus
    revision: int = Field(ge=1)
    run_ids: tuple[str, ...]
    created_at: datetime
    updated_at: datetime
    expires_at: datetime
    usage: SessionUsage
    persistence: Literal["sqlite"] = "sqlite"
    recoverable_after_restart: bool = True
    phase: str = "discussion"
    mode: str = "approval_required"
    workspace_root: str | None = None
    scope_revision: int = Field(default=1, ge=1)
    disabled_plugin_ids: tuple[str, ...] = ()


class SessionReplayEntry(BaseModel):
    """Bounded client projection used to rebuild visible Console history."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    entry_id: str = Field(min_length=1)
    sequence: int = Field(ge=1)
    run_id: str | None = None
    kind: Literal["user", "assistant", "tool", "system", "interaction", "run_status"]
    content: str | None = None
    reasoning: str | None = None
    tool_name: str | None = None
    tool_status: str | None = None
    tool_summary: dict[str, object] | None = None
    interaction: dict[str, object] | None = None
    run_status: str | None = None
    duration_ms: int | None = Field(default=None, ge=0)
    attachments: tuple[dict[str, object], ...] = ()
    created_at: datetime


class SessionResumeResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    metadata: SessionMetadata
    replay: tuple[SessionReplayEntry, ...] = ()
    interaction_request: InteractionRequest | None = None
