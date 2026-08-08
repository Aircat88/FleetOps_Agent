"""Proactive Session expiry lifecycle coordinator."""

from __future__ import annotations

import asyncio
import logging
from typing import Protocol


class ExpirableSessions(Protocol):
    async def expire_due_sessions(self) -> tuple[str, ...]: ...


_LOGGER = logging.getLogger(__name__)


class SessionExpiryCoordinator:
    def __init__(
        self,
        sessions: ExpirableSessions,
        *,
        scan_interval_seconds: float = 5.0,
    ) -> None:
        if scan_interval_seconds <= 0:
            raise ValueError("Session expiry scan interval must be positive")
        self._sessions = sessions
        self._scan_interval_seconds = scan_interval_seconds
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(
            self._run(), name="fleetops-session-expiry"
        )

    async def close(self) -> None:
        task = self._task
        self._task = None
        if task is None:
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def run_once(self) -> tuple[str, ...]:
        return await self._sessions.expire_due_sessions()

    async def _run(self) -> None:
        try:
            while True:
                await asyncio.sleep(self._scan_interval_seconds)
                try:
                    await self.run_once()
                except Exception:
                    _LOGGER.exception("Session expiry scan failed")
        except asyncio.CancelledError:
            return
