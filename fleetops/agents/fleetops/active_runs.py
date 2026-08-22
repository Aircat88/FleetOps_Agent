"""Process-local ownership of active persistent Runs."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from fleetops.agent_runtime.run_context import CancellationToken


@dataclass(frozen=True, slots=True)
class ActiveRun:
    session_id: str
    run_id: str
    actor_id: str
    cancellation: CancellationToken
    task: asyncio.Task[object]


class ActiveRunRegistry:
    def __init__(self) -> None:
        self._runs: dict[str, ActiveRun] = {}

    def register(
        self,
        session_id: str,
        run_id: str,
        actor_id: str,
        cancellation: CancellationToken,
    ) -> ActiveRun:
        if session_id in self._runs:
            raise RuntimeError("Session already has a process-local active Run")
        task = asyncio.current_task()
        if task is None:
            raise RuntimeError("Active Run registration requires an asyncio Task")
        active = ActiveRun(session_id, run_id, actor_id, cancellation, task)
        self._runs[session_id] = active

        def remove(_task: asyncio.Task[object]) -> None:
            if self._runs.get(session_id) is active:
                self._runs.pop(session_id, None)

        task.add_done_callback(remove)
        return active

    def unregister(self, session_id: str, run_id: str) -> None:
        active = self._runs.get(session_id)
        if active is not None and active.run_id == run_id:
            self._runs.pop(session_id, None)

    def cancel(self, session_id: str) -> ActiveRun | None:
        active = self._runs.get(session_id)
        if active is not None:
            active.cancellation.cancel()
        return active

    def cancel_actor_run(self, actor_id: str) -> ActiveRun | None:
        matches = tuple(
            item for item in self._runs.values() if item.actor_id == actor_id
        )
        if len(matches) > 1:
            raise RuntimeError("Actor has multiple active Runs")
        if not matches:
            return None
        matches[0].cancellation.cancel()
        return matches[0]

    async def cancel_all(self) -> None:
        active = tuple(self._runs.values())
        for item in active:
            item.cancellation.cancel()
        if active:
            await asyncio.gather(
                *(item.task for item in active), return_exceptions=True
            )

    async def wait_all(self) -> None:
        active = tuple(self._runs.values())
        if active:
            await asyncio.gather(
                *(item.task for item in active), return_exceptions=True
            )

    def get(self, session_id: str) -> ActiveRun | None:
        return self._runs.get(session_id)

    def get_actor(self, actor_id: str) -> ActiveRun | None:
        matches = tuple(item for item in self._runs.values() if item.actor_id == actor_id)
        if len(matches) > 1:
            raise RuntimeError("Actor has multiple active Runs")
        return matches[0] if matches else None
