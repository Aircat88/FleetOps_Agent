"""Stable contracts shared by plugin providers and consumers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Generic, Mapping, Protocol, TypeVar, Literal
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

    def __post_init__(self) -> None:
        if not _INSTRUCTION.fullmatch(self.instruction_id):
            raise ValueError(f"invalid instruction id: {self.instruction_id}")
        if not self.text.strip() or len(self.text.encode("utf-8")) > 4 * 1024:
            raise ValueError("instruction text is blank or exceeds 4 KiB")
        if not self.tool_names or len(set(self.tool_names)) != len(self.tool_names):
            raise ValueError("instruction must reference one or more unique tools")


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


@dataclass(frozen=True, slots=True)
class PluginLimits:
    max_plugins: int = 32
    max_tools_per_plugin: int = 16
    max_services_per_plugin: int = 32
    max_required_services_per_plugin: int = 32
    max_provided_services_per_plugin: int = 32
    max_instructions_per_plugin: int = 4
    max_instruction_bytes: int = 8 * 1024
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
        }

    def canonical_json(self) -> str:
        return json.dumps(self.as_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    @property
    def snapshot_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()
