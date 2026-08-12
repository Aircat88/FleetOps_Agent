"""Optional semantic task records with no authorization meaning."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator


class TaskRecordStepInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    local_ref: str = Field(min_length=1)
    title: str = Field(min_length=1)
    status: Literal["pending", "in_progress", "completed", "blocked"]
    verification_intent: str = Field(min_length=1)


class UpdateTaskRecordInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    goal: str = Field(min_length=1)
    steps: tuple[TaskRecordStepInput, ...] = Field(min_length=1)


class PersistedTaskRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    task_record_id: str = Field(min_length=1)
    session_id: str = Field(min_length=1)
    root_user_message_id: str = Field(min_length=1)
    revision: int = Field(ge=1)
    created_at: datetime
    updated_at: datetime
    content: UpdateTaskRecordInput

    @field_validator("created_at", "updated_at")
    @classmethod
    def require_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("task-record timestamps must be UTC aware")
        return value


class TaskRecordPersistence(Protocol):
    async def update_task_record(
        self,
        session_id: str,
        root_user_message_id: str,
        content: UpdateTaskRecordInput,
    ) -> PersistedTaskRecord: ...

    async def get_latest_task_record(
        self, session_id: str, root_user_message_id: str
    ) -> PersistedTaskRecord | None: ...
