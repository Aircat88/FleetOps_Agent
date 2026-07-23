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

    @field_validator("occurred_at")
    @classmethod
    def require_aware_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("audit timestamp must be UTC aware")
        return value


class DiagnosisAuditRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    event: Literal["diagnosis_summary"] = "diagnosis_summary"
    occurred_at: datetime
    run_id: str = Field(min_length=1)
    actor_id: str = Field(min_length=1)
    environment_id: str = Field(min_length=1)
    model_id: str = Field(min_length=1)
    agent_version: str = Field(min_length=1)
    workflow_id: str = Field(min_length=1)
    workflow_version: str = Field(min_length=1)
    prompt_version: str = Field(min_length=1)
    policy_version: str = Field(min_length=1)
    target_ids: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    status: str = Field(min_length=1)
    error_code: str | None = None

    @field_validator("occurred_at")
    @classmethod
    def require_aware_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("audit timestamp must be UTC aware")
        return value


class AuditPort(Protocol):
    async def append(self, record: AuditRecord | DiagnosisAuditRecord) -> None: ...
