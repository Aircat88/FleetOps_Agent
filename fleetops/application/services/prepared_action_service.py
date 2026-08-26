"""Canonical prepared action: the sole approval and execution object."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from enum import StrEnum
import hashlib
import json
import math
from secrets import token_urlsafe
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator

from fleetops.application.ports.local_execution import FrozenLocalExecution
from fleetops.application.services.verification_service import VerificationContract


class ReplaySemantics(StrEnum):
    REPLAY_SAFE = "replay_safe"
    IDEMPOTENT_BY_KEY = "idempotent_by_key"
    NON_REPLAYABLE = "non_replayable"


class EffectDescriptor(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    effect_class: str = Field(min_length=1)
    external_side_effect: bool
    reversible: bool


class ActionPreview(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    details: Mapping[str, JsonValue]


class PolicySnapshot(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    policy_version: str = Field(min_length=1)
    config_revision: int = Field(ge=1)
    session_scope_revision: int = Field(ge=1)
    capability_clauses: tuple[Mapping[str, JsonValue], ...]
    rule_set_refs: tuple[str, ...]


class NoExecutionSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["none"] = "none"
    schema_version: Literal["v1"] = "v1"


class LocalExecutionSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["local_execution"] = "local_execution"
    schema_version: Literal["v1"] = "v1"
    execution: FrozenLocalExecution


class RemoteHostExecutionSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    machine_id: str = Field(min_length=1)
    configuration_revision: int = Field(ge=1)
    host_key_fingerprint: str = Field(min_length=1)
    working_directory: str = Field(min_length=1)


class RemoteWorkspaceExecutionSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["remote_workspace"] = "remote_workspace"
    schema_version: Literal["v1"] = "v1"
    host: RemoteHostExecutionSnapshot
    root_path: str = Field(min_length=1)


class RemoteExecutionSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["remote_execution"] = "remote_execution"
    schema_version: Literal["v1"] = "v1"
    hosts: tuple[RemoteHostExecutionSnapshot, ...] = Field(min_length=1)
    command: str = Field(min_length=1)
    working_directories: tuple[str, ...] = Field(min_length=1)
    verification_commands: tuple[tuple[str, ...], ...]


ExecutionSnapshot = Annotated[
    NoExecutionSnapshot | LocalExecutionSnapshot | RemoteWorkspaceExecutionSnapshot | RemoteExecutionSnapshot,
    Field(discriminator="kind"),
]


class PreparedAction(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    action_id: str = Field(min_length=1)
    action_version: str = Field(min_length=1)
    created_at: datetime
    expires_at: datetime
    actor_id: str = Field(min_length=1)
    session_id: str = Field(min_length=1)
    session_scope_revision: int = Field(ge=1)
    config_revision: int = Field(ge=1)
    environment_id: str = Field(min_length=1)
    root_user_message_id: str = Field(min_length=1)
    source_run_id: str = Field(min_length=1)
    source_call_id: str = Field(min_length=1)
    requested_by: Literal["model", "user", "runtime"]
    tool_name: str = Field(min_length=1)
    risk: str = "unknown"
    tool_version: str = Field(min_length=1)
    tool_schema_hash: str = Field(min_length=64, max_length=64)
    tool_binding_hash: str | None = Field(default=None, min_length=64, max_length=64)
    parser_id: str | None
    parser_version: str | None
    executor_version: str = Field(min_length=1)
    adapter_version: str | None
    normalized_arguments: Mapping[str, JsonValue]
    resolved_targets: tuple[str, ...]
    workspace_root: str | None
    identity_refs: tuple[str, ...]
    inventory_snapshot_id: str | None
    execution_snapshot: ExecutionSnapshot
    effect: EffectDescriptor
    preview: ActionPreview
    verification_contract: VerificationContract
    replay_semantics: ReplaySemantics
    idempotency_key: str | None
    policy_snapshot: PolicySnapshot
    action_hash: str = Field(min_length=64, max_length=64)

    @field_validator("created_at", "expires_at")
    @classmethod
    def require_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("prepared-action timestamps must be UTC aware")
        return value

    @model_validator(mode="after")
    def validate_replay_contract(self) -> "PreparedAction":
        if self.replay_semantics is ReplaySemantics.IDEMPOTENT_BY_KEY and not self.idempotency_key:
            raise ValueError("idempotent-by-key action requires an idempotency key")
        if self.expires_at <= self.created_at:
            raise ValueError("prepared-action expiry must follow creation")
        return self

    @field_validator("execution_snapshot", mode="before")
    @classmethod
    def upgrade_legacy_execution_snapshot(cls, value: object) -> object:
        if value == {}:
            return {"kind": "none", "schema_version": "v1"}
        if isinstance(value, Mapping) and "kind" not in value:
            return {
                "kind": "local_execution",
                "schema_version": "v1",
                "execution": dict(value),
            }
        return value

    def hash_payload(self) -> dict[str, JsonValue]:
        excluded = {"action_hash"}
        if self.action_version == "prepared-action-v1":
            excluded.add("risk")
        return self.model_dump(mode="json", exclude=excluded)


class GovernanceDecision(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    decision_id: str = Field(min_length=1)
    prepared_action_id: str = Field(min_length=1)
    prepared_action_hash: str = Field(min_length=64, max_length=64)
    disposition: Literal["allow", "ask", "deny"]
    reason_code: str = Field(min_length=1)
    matched_rule_ids: tuple[str, ...]
    authorization_source: Literal["policy", "once", "session_grant", "full_auto"]
    evaluated_at: datetime
    grantable: bool = False

    _require_utc = field_validator("evaluated_at")(PreparedAction.require_utc.__func__)


class SingleUseAuthorization(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    authorization_id: str = Field(min_length=1)
    interaction_id: str = Field(min_length=1)
    prepared_action_id: str = Field(min_length=1)
    prepared_action_hash: str = Field(min_length=64, max_length=64)
    actor_id: str = Field(min_length=1)
    session_id: str = Field(min_length=1)
    issued_at: datetime
    expires_at: datetime
    consumed_at: datetime | None = None

    _require_utc = field_validator(
        "issued_at", "expires_at"
    )(PreparedAction.require_utc.__func__)

    @field_validator("consumed_at")
    @classmethod
    def require_optional_utc(cls, value: datetime | None) -> datetime | None:
        if value is not None:
            PreparedAction.require_utc(value)
        return value

    @model_validator(mode="after")
    def validate_lifetime(self) -> "SingleUseAuthorization":
        if self.expires_at <= self.issued_at:
            raise ValueError("authorization expiry must follow issuance")
        if self.consumed_at is not None and self.consumed_at < self.issued_at:
            raise ValueError("authorization consumption cannot precede issuance")
        return self


class ReusableGrant(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    grant_id: str = Field(min_length=1)
    actor_id: str = Field(min_length=1)
    session_id: str = Field(min_length=1)
    tool_name: str = Field(min_length=1)
    tool_schema_hash: str = Field(min_length=64, max_length=64)
    tool_binding_hash: str | None = Field(default=None, min_length=64, max_length=64)
    operation_family: str = Field(min_length=1)
    workspace_root: str | None
    path_scope: tuple[str, ...]
    machine_scope: tuple[str, ...]
    identity_refs: tuple[str, ...]
    effect_class: str = Field(min_length=1)
    policy_version: str = Field(min_length=1)
    config_revision: int = Field(ge=1)
    session_scope_revision: int = Field(ge=1)
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None = None

    _require_utc = field_validator(
        "created_at", "expires_at"
    )(PreparedAction.require_utc.__func__)

    @field_validator("revoked_at")
    @classmethod
    def require_optional_utc(cls, value: datetime | None) -> datetime | None:
        if value is not None:
            PreparedAction.require_utc(value)
        return value

    @model_validator(mode="after")
    def validate_scope(self) -> "ReusableGrant":
        if self.expires_at <= self.created_at:
            raise ValueError("grant expiry must follow creation")
        if self.revoked_at is not None and self.revoked_at < self.created_at:
            raise ValueError("grant revocation cannot precede creation")
        if self.machine_scope != tuple(sorted(set(self.machine_scope))):
            raise ValueError("grant machine scope must be sorted and unique")
        return self


class PreparedActionError(RuntimeError):
    def __init__(self, code: str, safe_message: str) -> None:
        self.code = code
        self.safe_message = safe_message
        super().__init__(safe_message)


class PreparedActionService:
    version = "prepared-action-v2"

    def __init__(
        self,
        *,
        ttl: timedelta = timedelta(minutes=10),
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        id_factory: Callable[[], str] | None = None,
    ) -> None:
        if ttl <= timedelta(0):
            raise ValueError("prepared-action TTL must be positive")
        self._ttl = ttl
        self._clock = clock
        self._id_factory = id_factory or (lambda: f"action-{token_urlsafe(18)}")

    def create(self, **values: object) -> PreparedAction:
        now = self._clock().astimezone(timezone.utc)
        payload = {
            "action_id": self._id_factory(),
            "action_version": self.version,
            "created_at": now,
            "expires_at": now + self._ttl,
            **values,
        }
        provisional = PreparedAction(**payload, action_hash="0" * 64)  # type: ignore[arg-type]
        return provisional.model_copy(update={"action_hash": canonical_hash(provisional.hash_payload())})

    @staticmethod
    def verify(action: PreparedAction) -> None:
        if canonical_hash(action.hash_payload()) != action.action_hash:
            raise PreparedActionError("prepared_action_tampered", "Prepared action hash does not match")


def canonical_hash(value: JsonValue | Mapping[str, JsonValue]) -> str:
    def reject_non_finite(item: object) -> object:
        if isinstance(item, float) and not math.isfinite(item):
            raise ValueError("canonical JSON forbids non-finite numbers")
        if isinstance(item, dict):
            return {str(key): reject_non_finite(child) for key, child in item.items()}
        if isinstance(item, (list, tuple)):
            return [reject_non_finite(child) for child in item]
        return item

    encoded = json.dumps(
        reject_non_finite(dict(value)),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
