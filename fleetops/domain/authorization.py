"""Session scope and reusable authorization value objects."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
import hashlib
import json

from pydantic import BaseModel, ConfigDict, Field, model_validator


class GrantStatus(StrEnum):
    ACTIVE = "active"
    REVOKED = "revoked"
    EXPIRED = "expired"


class SessionScope(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    workspace_root: str = Field(min_length=1)
    machine_ids: tuple[str, ...] = ()
    identity_refs: tuple[str, ...] = ()
    scope_revision: int = Field(ge=1)
    machine_config_revision: int = Field(ge=1)

    @model_validator(mode="after")
    def sorted_unique(self) -> SessionScope:
        for field_name in ("machine_ids", "identity_refs"):
            value = getattr(self, field_name)
            if value != tuple(sorted(set(value))):
                raise ValueError(f"{field_name} must be sorted and unique")
        return self


class ReusableGrant(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    grant_id: str = Field(min_length=1)
    session_id: str = Field(min_length=1)
    tool_name: str = Field(min_length=1)
    operation_family: str = Field(min_length=1)
    file_scope: tuple[str, ...] = ()
    workspace_root: str = Field(min_length=1)
    machine_ids: tuple[str, ...] = ()
    identity_refs: tuple[str, ...] = ()
    effect_class: str = Field(min_length=1)
    scope_revision: int = Field(ge=1)
    machine_config_revision: int = Field(ge=1)
    source_plan_id: str = Field(min_length=1)
    status: GrantStatus = GrantStatus.ACTIVE
    created_at: datetime
    expires_at: datetime | None = None

    @property
    def subject_digest(self) -> str:
        payload = self.model_dump(mode="json", exclude={"grant_id", "status", "created_at", "expires_at"})
        return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def matches(
        self,
        *,
        tool_name: str,
        operation_family: str,
        paths: tuple[str, ...],
        scope: SessionScope,
        source_plan_id: str,
        now: datetime | None = None,
    ) -> bool:
        current = now or datetime.now(timezone.utc)
        return (
            self.status is GrantStatus.ACTIVE
            and (self.expires_at is None or current < self.expires_at)
            and self.tool_name == tool_name
            and self.operation_family == operation_family
            and set(paths).issubset(self.file_scope)
            and self.workspace_root == scope.workspace_root
            and set(scope.machine_ids).issubset(self.machine_ids)
            and set(scope.identity_refs).issubset(self.identity_refs)
            and self.scope_revision == scope.scope_revision
            and self.machine_config_revision == scope.machine_config_revision
            and self.source_plan_id == source_plan_id
        )

