"""Mandatory append-only Tool audit contract."""

from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator


class AuditEvent(StrEnum):
    PROPOSED = "proposed"
    DENIED = "denied"
    STARTED = "started"
    COMPLETED = "completed"
    FAILED = "failed"
    AWAITING_APPROVAL = "awaiting_approval"
    AUTHORIZED = "authorized"


class AuditRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    event: AuditEvent
    occurred_at: datetime
    run_id: str = Field(min_length=1)
    call_id: str = Field(min_length=1)
    actor_id: str = Field(min_length=1)
    environment_id: str = Field(min_length=1)
    tool_name: str = Field(min_length=1)
    target_ids: tuple[str, ...]
    arguments_digest: str = Field(min_length=64, max_length=64)
    status: str | None = None
    error_code: str | None = None
    prepared_action_id: str | None = None
    prepared_action_hash: str | None = None
    approval_id: str | None = None
    authorization_id: str | None = None
    session_id: str | None = None
    session_revision: int | None = None
    project_id: str | None = None
    workspace_root: str | None = None

    @field_validator("occurred_at")
    @classmethod
    def require_aware_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("audit timestamp must be UTC aware")
        return value


class RunAuditRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    event: Literal["run_summary"] = "run_summary"
    occurred_at: datetime
    run_id: str = Field(min_length=1)
    session_id: str | None = None
    session_revision: int | None = Field(default=None, ge=1)
    project_id: str | None = None
    actor_id: str = Field(min_length=1)
    environment_id: str = Field(min_length=1)
    model_id: str = Field(min_length=1)
    agent_version: str = Field(min_length=1)
    workflow_id: str = Field(min_length=1)
    workflow_version: str = Field(min_length=1)
    prompt_version: str = Field(min_length=1)
    policy_version: str = Field(min_length=1)
    evidence_refs: tuple[str, ...]
    status: str = Field(min_length=1)
    response_status: str | None = None
    error_code: str | None = None

    @field_validator("occurred_at")
    @classmethod
    def require_aware_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("audit timestamp must be UTC aware")
        return value


class SessionRunAuditRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    event: Literal["session_run"] = "session_run"
    occurred_at: datetime
    session_id: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    actor_id: str = Field(min_length=1)
    environment_id: str = Field(min_length=1)
    revision: int = Field(ge=1)
    session_status: str = Field(min_length=1)
    response_status: str | None = None
    error_code: str | None = None

    @field_validator("occurred_at")
    @classmethod
    def require_aware_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("audit timestamp must be UTC aware")
        return value


class SessionLifecycleAuditRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    event: Literal[
        "session_created",
        "session_closed",
        "session_expired",
        "stale_revision_rejected",
        "actor_mismatch_rejected",
        "prepared_action_approved",
        "prepared_action_denied",
        "workspace_changed",
    ]
    occurred_at: datetime
    session_id: str = Field(min_length=1)
    actor_id: str = Field(min_length=1)
    environment_id: str = Field(min_length=1)
    revision: int = Field(ge=1)
    session_status: str = Field(min_length=1)
    error_code: str | None = None

    @field_validator("occurred_at")
    @classmethod
    def require_aware_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("audit timestamp must be UTC aware")
        return value


class ControlledExecutionAuditRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    event: Literal[
        "write_step_started",
        "write_step_completed",
        "verification_started",
        "verification_completed",
        "execution_stopped",
    ]
    occurred_at: datetime
    session_id: str = Field(min_length=1)
    session_revision: int = Field(ge=1)
    run_id: str = Field(min_length=1)
    call_id: str = Field(min_length=1)
    prepared_action_id: str = Field(min_length=1)
    prepared_action_hash: str = Field(min_length=64, max_length=64)
    approval_id: str = Field(min_length=1)
    authorization_id: str = Field(min_length=1)
    actor_id: str = Field(min_length=1)
    environment_id: str = Field(min_length=1)
    batch_id: str | None = None
    step_id: str | None = None
    target_id: str | None = None
    command_digest: str | None = Field(default=None, min_length=64, max_length=64)
    dispatch_status: str | None = None
    effect_status: str | None = None
    exit_status: int | None = None
    verification_passed: bool | None = None
    error_code: str | None = None

    @field_validator("occurred_at")
    @classmethod
    def require_aware_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("audit timestamp must be UTC aware")
        return value


class LocalProcessAuditRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    event: Literal[
        "local_process_starting",
        "local_process_started",
        "local_process_observed",
        "local_process_killed",
        "local_process_settled",
        "local_process_failed",
    ]
    occurred_at: datetime
    process_id: str = Field(min_length=16)
    pid: int | None = Field(default=None, gt=0)
    session_id: str = Field(min_length=1)
    source_run_id: str = Field(min_length=1)
    source_call_id: str = Field(min_length=1)
    operation_call_id: str | None = None
    previous_status: str | None = None
    final_status: str | None = None
    settlement_reason: str | None = None
    error_code: str | None = None
    execution_digest: str = Field(min_length=64, max_length=64)
    settings_digest: str = Field(min_length=64, max_length=64)

    @field_validator("occurred_at")
    @classmethod
    def require_aware_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("audit timestamp must be UTC aware")
        return value


class PluginLifecycleAuditRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    event: Literal["plugin_lifecycle"] = "plugin_lifecycle"
    occurred_at: datetime
    plugin_id: str = Field(min_length=3, max_length=64)
    implementation_id: str = Field(min_length=1, max_length=256)
    implementation_version: str = Field(min_length=1, max_length=128)
    phase: Literal["initialize", "close", "health"]
    previous_status: str | None = Field(default=None, max_length=32)
    status: str = Field(min_length=1, max_length=32)
    code: str = Field(min_length=1, max_length=128)
    safe_summary: str = Field(min_length=1, max_length=1024)
    correlation_id: str = Field(min_length=16, max_length=128)

    @field_validator("occurred_at")
    @classmethod
    def require_aware_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("audit timestamp must be UTC aware")
        return value


class AuditPort(Protocol):
    async def append(
        self,
        record: AuditRecord
        | RunAuditRecord
        | SessionRunAuditRecord
        | SessionLifecycleAuditRecord
        | ControlledExecutionAuditRecord
        | LocalProcessAuditRecord
        | PluginLifecycleAuditRecord,
    ) -> None: ...
