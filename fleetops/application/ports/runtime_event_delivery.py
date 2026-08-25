"""Host-owned asynchronous delivery contract for plugin subscribers."""

from __future__ import annotations

from typing import Protocol


class RuntimeEventDeliveryPort(Protocol):
    async def publish(self, event: object) -> None: ...

    async def drain(self, timeout_seconds: float = 5.0) -> None: ...

