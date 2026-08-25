"""Stable contracts shared by plugin providers and consumers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Any, Generic, Mapping, Protocol, TypeVar, Literal
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator

from fleetops.application.ports.plugin import ServiceKey
from fleetops.tools.core.base import FleetOpsTool


T = TypeVar("T")
_ID = re.compile(r"^[a-z][a-z0-9_.-]{2,63}$")
_INSTRUCTION = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


@dataclass(frozen=True, slots=True)
class PluginDescriptor:
    plugin_id: str
    display_name: str
    owner: str
    contract_version: int
    implementation_id: str
    implementation_version: str
    state_schema_version: int | None = None
    requires: tuple[ServiceKey[object], ...] = ()
    provides: tuple[ServiceKey[object], ...] = ()

    def __post_init__(self) -> None:
        if not _ID.fullmatch(self.plugin_id):
            raise ValueError(f"invalid plugin id: {self.plugin_id}")
        if not self.display_name.strip() or not self.owner.strip():
            raise ValueError("plugin display_name and owner must not be blank")
        if not self.implementation_id.strip() or not self.implementation_version.strip():
            raise ValueError("plugin implementation identity must not be blank")
        if self.contract_version < 1 or (
            self.state_schema_version is not None and self.state_schema_version < 1
        ):
            raise ValueError("plugin contract versions must be positive")
        if len({item.identity for item in self.requires}) != len(self.requires):
            raise ValueError("plugin requirements must be unique")
        if len({item.identity for item in self.provides}) != len(self.provides):
            raise ValueError("plugin providers must be unique")


@dataclass(frozen=True, slots=True)
class ServiceBinding(Generic[T]):
    key: ServiceKey[T]
    value: T


@dataclass(frozen=True, slots=True)
class CoreServiceBinding(Generic[T]):
    """Explicit implementation identity for an application-composed Service."""

    key: ServiceKey[T]
    value: T
    implementation_id: str
    implementation_version: str

    def __post_init__(self) -> None:
        if not self.implementation_id.strip() or not self.implementation_version.strip():
            raise ValueError("core service implementation identity must not be blank")


@dataclass(frozen=True, slots=True)
class ModelInstruction:
    instruction_id: str
    text: str
    tool_names: tuple[str, ...]
    prompt_id: str | None = None
    prompt_version: str | None = None
    prompt_sha256: str | None = None
    token_budget: int | None = None

    def __post_init__(self) -> None:
        if not _INSTRUCTION.fullmatch(self.instruction_id):
            raise ValueError(f"invalid instruction id: {self.instruction_id}")
        # Claude-derived policy prompts include taxonomy examples and explicit
        # negative cases.  Keep one bounded static instruction instead of
        # splitting that contract into an untracked parallel prompt.
        if not self.text.strip() or len(self.text.encode("utf-8")) > 16 * 1024:
            raise ValueError("instruction text is blank or exceeds 16 KiB")
        if not self.tool_names or len(set(self.tool_names)) != len(self.tool_names):
            raise ValueError("instruction must reference one or more unique tools")
        audit_values = (self.prompt_id, self.prompt_version, self.prompt_sha256, self.token_budget)
        if any(value is not None for value in audit_values):
            if (
                not self.prompt_id or not self.prompt_version
                or not isinstance(self.prompt_sha256, str)
                or not re.fullmatch(r"[0-9a-f]{64}", self.prompt_sha256)
                or not isinstance(self.token_budget, int) or self.token_budget <= 0
            ):
                raise ValueError("instruction prompt audit is incomplete")

    def audit_payload(self) -> dict[str, object] | None:
        if self.prompt_id is None:
            return None
        return {
            "prompt_id": self.prompt_id,
            "runtime_version": self.prompt_version,
            "runtime_sha256": self.prompt_sha256,
            "token_budget": self.token_budget,
        }


@dataclass(frozen=True, slots=True)
class ContextContributionRequest:
    """Host-created, bounded input for a dynamic context contributor."""

    access: Any
    user_text: str
    request_id: str
    token_budget: int
    cancellation: Any
    iteration: int = 0
    phase: Literal["initial", "subsequent"] = "initial"

    def __post_init__(self) -> None:
        if not self.request_id.strip() or self.token_budget <= 0 or self.iteration < 0:
            raise ValueError("context contribution request is invalid")
        if len(self.user_text.encode("utf-8")) > 16 * 1024:
            raise ValueError("context contribution input is too large")


@dataclass(frozen=True, slots=True)
class ContextAttachment:
    contributor_id: str
    attachment_id: str
    kind: str
    text: str
    citations: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.contributor_id.strip() or not self.attachment_id.strip() or not self.kind.strip():
            raise ValueError("context attachment identity must not be blank")
        if not self.text.strip() or len(self.text.encode("utf-8")) > 4096:
            raise ValueError("context attachment text is invalid")


class ContextContributor(Protocol):
    contributor_id: str
    max_attachments: int
    max_bytes: int

    async def contribute(
        self, request: ContextContributionRequest
    ) -> tuple[ContextAttachment, ...]: ...


class RuntimeEventSubscriber(Protocol):
    subscription_id: str
    event_types: tuple[str, ...]

    async def handle(self, event: Any) -> None: ...


class PluginHealth(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["starting", "ready", "degraded", "failed", "stopped"]
    code: str = Field(min_length=1, max_length=128)
    safe_summary: str = Field(min_length=1, max_length=1024)
    checked_at: datetime
    correlation_id: str | None = Field(default=None, max_length=128)

    @field_validator("checked_at")
    @classmethod
    def require_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timezone.utc.utcoffset(value):
            raise ValueError("checked_at must be UTC aware")
        return value


@dataclass(frozen=True, slots=True)
class PluginContribution:
    services: tuple[ServiceBinding[object], ...] = ()
    tools: tuple[FleetOpsTool, ...] = ()
    instructions: tuple[ModelInstruction, ...] = ()
    context_contributors: tuple[ContextContributor, ...] = ()
    event_subscribers: tuple[RuntimeEventSubscriber, ...] = ()
    audit_assets: tuple[dict[str, object], ...] = ()


@dataclass(frozen=True, slots=True)
class PluginLimits:
    max_plugins: int = 32
    max_tools_per_plugin: int = 16
    max_services_per_plugin: int = 32
    max_required_services_per_plugin: int = 32
    max_provided_services_per_plugin: int = 32
    max_instructions_per_plugin: int = 4
    # One Claude-derived policy may include complete examples and exclusions.
    max_instruction_bytes: int = 16 * 1024
    max_context_contributors_per_plugin: int = 4
    max_event_subscribers_per_plugin: int = 8
    max_context_attachment_bytes: int = 2 * 1024
    max_config_bytes: int = 64 * 1024
    max_tool_schema_bytes: int = 64 * 1024


class ServiceResolver(Protocol):
    def require(self, key: ServiceKey[T]) -> T: ...


class PluginModule(Protocol):
    descriptor: PluginDescriptor
    contribution: PluginContribution

    async def initialize(self) -> None: ...
    async def health(self) -> PluginHealth: ...
    async def close(self) -> None: ...


class PluginFactory(Protocol):
    descriptor: PluginDescriptor
    config_model: type[BaseModel]

    def create(self, config: BaseModel, services: ServiceResolver, data_dir: Path) -> PluginModule: ...


@dataclass(frozen=True, slots=True)
class PluginSnapshot:
    descriptor: PluginDescriptor
    config_fingerprint: str
    resolution_hash: str
    tools: tuple[dict[str, str], ...]
    instructions: tuple[dict[str, object], ...]
    context_contributors: tuple[dict[str, object], ...] = ()
    event_subscriptions: tuple[str, ...] = ()
    audit_assets: tuple[dict[str, object], ...] = ()

    @property
    def plugin_id(self) -> str:
        return self.descriptor.plugin_id

    def as_dict(self) -> dict[str, object]:
        descriptor = self.descriptor
        return {
            "snapshot_schema_version": 1,
            "id": descriptor.plugin_id,
            "owner": descriptor.owner,
            "contract_version": descriptor.contract_version,
            "implementation": {
                "id": descriptor.implementation_id,
                "version": descriptor.implementation_version,
            },
            "state_schema_version": descriptor.state_schema_version,
            "config_fingerprint": self.config_fingerprint,
            "resolution_hash": self.resolution_hash,
            "requires": [
                {"name": key.name, "version": key.contract_version}
                for key in descriptor.requires
            ],
            "provides": [
                {"name": key.name, "version": key.contract_version}
                for key in descriptor.provides
            ],
            "tools": list(self.tools),
            "instructions": list(self.instructions),
            "context_contributors": list(self.context_contributors),
            "event_subscriptions": list(self.event_subscriptions),
            "audit_assets": list(self.audit_assets),
        }

    def canonical_json(self) -> str:
        return json.dumps(self.as_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    @property
    def snapshot_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()
