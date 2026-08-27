"""Mandatory append-only audit contract."""

from datetime import datetime, timedelta
from enum import StrEnum
import re
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator


_SAFE_AUDIT_ERROR_CODE = re.compile(r"^[a-z][a-z0-9_]{0,127}$")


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


class KnowledgeAuditRecord(BaseModel):
    """Sanitized operational evidence for project Knowledge processing."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event: Literal[
        "knowledge_import_completed",
        "knowledge_import_degraded",
        "knowledge_import_failed",
        "knowledge_projection_completed",
        "knowledge_projection_failed",
        "knowledge_search_completed",
        "knowledge_search_failed",
    ]
    occurred_at: datetime
    project_id: str = Field(min_length=1)
    status: str = Field(min_length=1, max_length=32)
    stage: str | None = Field(default=None, max_length=64)
    job_id: str | None = Field(default=None, max_length=128)
    document_id: str | None = Field(default=None, max_length=128)
    version_id: str | None = Field(default=None, max_length=128)
    generation_id: str | None = Field(default=None, max_length=128)
    duration_ms: int = Field(ge=0)
    source_byte_count: int | None = Field(default=None, ge=0)
    extracted_character_count: int | None = Field(default=None, ge=0)
    token_count: int | None = Field(default=None, ge=0)
    chunk_count: int | None = Field(default=None, ge=0)
    embedding_cache_hits: int | None = Field(default=None, ge=0)
    embedding_cache_misses: int | None = Field(default=None, ge=0)
    result_document_ids: tuple[str, ...] = Field(default=(), max_length=5)
    semantic_unavailable: bool | None = None
    error_code: str | None = Field(default=None, max_length=128)

    @field_validator("occurred_at")
    @classmethod
    def require_aware_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("audit timestamp must be UTC aware")
        return value

    @field_validator("result_document_ids")
    @classmethod
    def require_result_document_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not item.strip() for item in value):
            raise ValueError("knowledge audit result document IDs must not be blank")
        return value

    @field_validator("error_code", mode="before")
    @classmethod
    def sanitize_error_code(cls, value: object) -> str | None:
        if value is None:
            return None
        if isinstance(value, str) and _SAFE_AUDIT_ERROR_CODE.fullmatch(value):
            return value
        return "knowledge_processing_failed"


class AuditPort(Protocol):
    async def append(
        self,
        record: AuditRecord
        | RunAuditRecord
        | SessionRunAuditRecord
        | SessionLifecycleAuditRecord
        | ControlledExecutionAuditRecord
        | LocalProcessAuditRecord
        | PluginLifecycleAuditRecord
        | KnowledgeAuditRecord,
    ) -> None: ...
