"""In-memory RuntimeEvent sink."""

import asyncio

from fleetops.agent_runtime.events import RuntimeEvent


class MemoryEventSink:
    def __init__(self) -> None:
        self.events: list[RuntimeEvent] = []
        self._lock = asyncio.Lock()

    async def emit(self, event: RuntimeEvent) -> None:
        async with self._lock:
            self.events.append(event)
