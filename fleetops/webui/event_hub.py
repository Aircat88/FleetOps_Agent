"""Bounded, non-blocking ProductEvent fan-out by Session."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from fleetops.interfaces.events import ProductEvent


@dataclass(frozen=True, slots=True)
class EventSubscription:
    session_id: str
    queue: asyncio.Queue[ProductEvent]
    _hub: "SessionEventHub"

    def close(self) -> None:
        self._hub.unsubscribe(self)


class SessionEventHub:
    def __init__(self, *, queue_size: int = 256) -> None:
        if queue_size < 1:
            raise ValueError("queue_size must be positive")
        self._queue_size = queue_size
        self._subscribers: dict[str, set[asyncio.Queue[ProductEvent]]] = {}

    def subscribe(self, session_id: str) -> EventSubscription:
        queue: asyncio.Queue[ProductEvent] = asyncio.Queue(maxsize=self._queue_size)
        self._subscribers.setdefault(session_id, set()).add(queue)
        return EventSubscription(session_id=session_id, queue=queue, _hub=self)

    def unsubscribe(self, subscription: EventSubscription) -> None:
        subscribers = self._subscribers.get(subscription.session_id)
        if subscribers is None:
            return
        subscribers.discard(subscription.queue)
        if not subscribers:
            self._subscribers.pop(subscription.session_id, None)

    async def emit(self, event: ProductEvent) -> None:
        for queue in tuple(self._subscribers.get(event.session_id, ())):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                pass

    def subscriber_count(self, session_id: str) -> int:
        return len(self._subscribers.get(session_id, ()))
