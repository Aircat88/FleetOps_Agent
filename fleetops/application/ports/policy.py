"""Protocol-neutral permission request and policy contracts."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from fleetops.application.ports.command_parser import ParsedCommand


class PolicyDisposition(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    REQUIRE_APPROVAL = "require_approval"


class CapabilityProtocol(StrEnum):
    INTERNAL = "internal"
    INVENTORY = "inventory"
    SHELL_ARGV = "shell_argv"
    CONTROLLED_SHELL = "controlled_shell"


class EffectClass(StrEnum):
    NONE = "none"
    READ = "read"
    WRITE = "write"
    UNKNOWN = "unknown"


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
class PermissionRequest:
    actor_id: str
    environment_id: str
    protocol: CapabilityProtocol
    resources: tuple[ResourceRef, ...]
    target_ids: tuple[str, ...]
    normalized_patterns: tuple[str, ...]
    parsed_commands: tuple[ParsedCommand, ...]
    working_directory: str | None
    path_scope: tuple[str, ...]
    network_scope: tuple[str, ...]
    effect_class: EffectClass
    risk: str
    timeout_seconds: float
    target_count: int
    concurrency_safe: bool
    tool_name: str
    tool_schema_hash: str
    parser_id: str | None
    parser_version: str | None
    policy_version: str
    executor_version: str
    model_declared_purpose: str | None = None
    service_ids: tuple[str, ...] = ()
    working_directories: tuple[str, ...] = ()
    inventory_snapshot_id: str | None = None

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
        if not all(required) or self.timeout_seconds <= 0 or self.target_count < 0:
            raise ValueError("permission request is incomplete")
        if self.target_count != len(self.target_ids):
            raise ValueError("permission target count does not match target IDs")


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    disposition: PolicyDisposition
    reason_code: str
    safe_reason: str

    def __post_init__(self) -> None:
        if not self.reason_code or not self.safe_reason:
            raise ValueError("policy decision reason must not be empty")


class PolicyEvaluator(Protocol):
    @property
    def version(self) -> str: ...

    async def evaluate(self, request: PermissionRequest) -> PolicyDecision: ...
