"""Versioned service identity shared by plugin providers and consumers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import re
from typing import Generic, Literal, Protocol, TypeVar


T = TypeVar("T")
_SERVICE_NAME = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")


@dataclass(frozen=True, slots=True)
class ServiceKey(Generic[T]):
    """Exact application-port identity; no compatible-version fallback exists."""

    name: str
    contract_version: int

    def __post_init__(self) -> None:
        if not _SERVICE_NAME.fullmatch(self.name):
            raise ValueError(f"invalid service key: {self.name}")
        if self.contract_version < 1:
            raise ValueError("service contract_version must be positive")

    @property
    def identity(self) -> tuple[str, int]:
        return self.name, self.contract_version


@dataclass(frozen=True, slots=True)
class PluginAvailability:
    """Safe cached availability used by the governed Tool execution path."""

    status: Literal["starting", "ready", "degraded", "failed", "stopped"]
    code: str
    safe_summary: str
    checked_at: datetime
    correlation_id: str | None = None


class PluginAvailabilityPort(Protocol):
    def availability(self, plugin_id: str) -> PluginAvailability | None: ...


@dataclass(frozen=True, slots=True)
class PluginLifecycleEvent:
    plugin_id: str
    implementation_id: str
    implementation_version: str
    phase: Literal["initialize", "close", "health"]
    previous_status: str | None
    status: str
    code: str
    safe_summary: str
    correlation_id: str
    occurred_at: datetime


class PluginLifecycleObserver(Protocol):
    async def record(self, event: PluginLifecycleEvent) -> None: ...


@dataclass(frozen=True, slots=True)
class PluginInventoryRecord:
    plugin_id: str
    implementation_id: str
    implementation_version: str
    status: str
    code: str
    safe_summary: str
    checked_at: datetime

    def as_dict(self) -> dict[str, str]:
        return {
            "plugin_id": self.plugin_id,
            "implementation_id": self.implementation_id,
            "implementation_version": self.implementation_version,
            "status": self.status,
            "code": self.code,
            "safe_summary": self.safe_summary,
            "checked_at": self.checked_at.isoformat(),
        }
