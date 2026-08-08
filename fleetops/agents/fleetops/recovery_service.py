"""Deterministic startup recovery without external-effect replay."""

from fleetops.agents.fleetops.session_store import SessionStore
from fleetops.agents.fleetops.tool_calls import ToolCallRecord


class SessionRecoveryService:
    def __init__(self, store: SessionStore) -> None:
        self._store = store

    async def recover(self) -> tuple[ToolCallRecord, ...]:
        await self._store.initialize()
        recover = getattr(self._store, "recover_incomplete_tool_calls")
        return await recover()

