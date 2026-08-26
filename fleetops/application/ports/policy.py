"""Protocol-neutral permission request and policy contracts."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from fleetops.application.ports.local_execution import FrozenLocalExecution


class PolicyDisposition(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    REQUIRE_APPROVAL = "require_approval"


class CapabilityProtocol(StrEnum):
    INTERNAL = "internal"
    INVENTORY = "inventory"
    SHELL_ARGV = "shell_argv"
    CONTROLLED_SHELL = "controlled_shell"
    REMOTE_SHELL = "remote_shell"

    LOCAL_SHELL = "local_shell"

class EffectClass(StrEnum):
    NONE = "none"
    READ = "read"
    WRITE = "write"
    UNKNOWN = "unknown"


class PlanStage(StrEnum):
    WRITE = "write"
    VERIFICATION = "verification"


class ResourceKind(StrEnum):
    ENVIRONMENT = "environment"
    HOST = "host"
    SERVICE = "service"
    PATH = "path"
    NETWORK = "network"


@dataclass(frozen=True, slots=True, order=True)
class ResourceRef:
    kind: ResourceKind
    resource_id: str

    def __post_init__(self) -> None:
        if not self.resource_id:
            raise ValueError("resource ID must not be empty")


@dataclass(frozen=True, slots=True)
class CapabilityClause:
    stage: PlanStage | None
    batch_id: str | None
    step_id: str | None
    target_id: str | None
    effect_class: EffectClass
    normalized_pattern: str
    path_scope: tuple[str, ...]
    timeout_seconds: float
    working_directory: str | None = None
    model_declared_purpose: str | None = None

    def __post_init__(self) -> None:
        if not self.normalized_pattern or self.timeout_seconds <= 0:
            raise ValueError("capability clause is incomplete")
        if self.stage is not None and not all(
            (self.batch_id, self.step_id, self.target_id)
        ):
            raise ValueError("plan clauses require batch, step, and target IDs")
        if self.stage is PlanStage.WRITE and self.effect_class is not EffectClass.WRITE:
            raise ValueError("write clause must have write effect")
        if (
            self.stage is PlanStage.VERIFICATION
            and self.effect_class is not EffectClass.READ
        ):
            raise ValueError("verification clause must have read effect")


@dataclass(frozen=True, slots=True)
class PermissionRequest:
    actor_id: str
    environment_id: str
    protocol: CapabilityProtocol
    resources: tuple[ResourceRef, ...]
    target_ids: tuple[str, ...]
    clauses: tuple[CapabilityClause, ...]
    risk: str
    target_count: int
    concurrency_safe: bool
    tool_name: str
    tool_schema_hash: str
    parser_id: str | None
    parser_version: str | None
    policy_version: str
    executor_version: str
    service_ids: tuple[str, ...] = ()
    inventory_snapshot_id: str | None = None
    workspace_root: str | None = None
    local_execution: FrozenLocalExecution | None = None
    tool_binding_hash: str | None = None

    def __post_init__(self) -> None:
        required = (
            self.actor_id,
            self.environment_id,
            self.risk,
            self.tool_name,
            self.tool_schema_hash,
            self.policy_version,
            self.executor_version,
        )
        if not all(required) or self.target_count < 0 or not self.clauses:
            raise ValueError("permission request is incomplete")
        if self.target_count != len(self.target_ids):
            raise ValueError("permission target count does not match target IDs")
        if (
            self.protocol is CapabilityProtocol.LOCAL_SHELL
            and self.local_execution is None
        ):
            raise ValueError("local Shell permission requires a frozen execution")
        if (
            self.protocol is not CapabilityProtocol.LOCAL_SHELL
            and self.local_execution is not None
        ):
            raise ValueError("non-local permission cannot carry local execution")


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    disposition: PolicyDisposition
    reason_code: str
    safe_reason: str
    matched_rule_ids: tuple[str, ...] = ()
    stage: PlanStage | None = None
    batch_id: str | None = None
    step_id: str | None = None
    target_id: str | None = None
    grantable: bool = False

    def __post_init__(self) -> None:
        if not self.reason_code or not self.safe_reason:
            raise ValueError("policy decision reason must not be empty")
        location = (self.batch_id, self.step_id, self.target_id)
        if self.stage is None and any(location):
            raise ValueError("policy decision location requires a stage")
        if self.stage is not None and not all(location):
            raise ValueError("policy decision stage requires a complete location")


class PolicyEvaluator(Protocol):
    @property
    def version(self) -> str: ...

    async def evaluate(self, request: PermissionRequest) -> PolicyDecision: ...
