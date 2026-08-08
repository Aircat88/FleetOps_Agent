"""Public SQLite-backed Session command facade."""

from __future__ import annotations

from typing import Mapping, Protocol

from fleetops.agents.fleetops.persistent_session_service import (
    PersistentFleetOpsSessionService,
)


class SessionRunObserver(Protocol):
    async def observe_session_run(
        self, snapshot: Mapping[str, object]
    ) -> None: ...


FleetOpsSessionService = PersistentFleetOpsSessionService

__all__ = ["FleetOpsSessionService", "SessionRunObserver"]
