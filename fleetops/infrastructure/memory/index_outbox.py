"""Lease-based consumer for disposable Memory retrieval indexes."""

from __future__ import annotations

import asyncio
from uuid import uuid4

from fleetops.application.ports.retrieval import RetrievalIndexPort
from fleetops.infrastructure.memory.repository import SQLiteMemoryRepository


class MemoryIndexOutboxWorker:
    def __init__(
        self, repository: SQLiteMemoryRepository, index: RetrievalIndexPort,
        *, poll_seconds: float = 0.2,
    ) -> None:
        self._repository = repository
        self._index = index
        self._poll_seconds = poll_seconds
        self._task: asyncio.Task[None] | None = None
        self._closed = False
        self._owner = f"memory-index-{uuid4().hex}"

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="fleetops-memory-index-outbox")

    async def drain_once(self) -> int:
        events = await self._repository.claim_index_events(owner=self._owner)
        delivered = 0
        for event in events:
            try:
                if event.operation == "delete":
                    await self._index.delete((event.memory_id,))
                elif event.operation == "upsert":
                    entry = await self._repository.index_entry(event.memory_id)
                    if entry is None:
                        await self._index.delete((event.memory_id,))
                    else:
                        await self._index.upsert((entry,))
                else:
                    raise ValueError("unknown memory index operation")
            except Exception as exc:
                await self._repository.release_index_event(
                    event, owner=self._owner, error=type(exc).__name__,
                )
            else:
                delivered += int(await self._repository.acknowledge_index_event(event, owner=self._owner))

        return delivered

    async def rebuild(self) -> None:
        await self._index.rebuild(await self._repository.all_index_entries())

    async def _run(self) -> None:
        while not self._closed:
            count = await self.drain_once()
            if count == 0:
                await asyncio.sleep(self._poll_seconds)

    async def close(self) -> None:
        self._closed = True
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
