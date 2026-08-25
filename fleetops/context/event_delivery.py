"""Host-owned durable RuntimeEvent delivery for plugin subscribers."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Protocol
from uuid import uuid4

from fleetops.agent_runtime.events import RuntimeEvent, RuntimeEventDelivery
from fleetops.plugins.contracts import RuntimeEventSubscriber


class RuntimeEventDeliveryStore(Protocol):
    async def append_runtime_event(
        self, event: RuntimeEvent, *, subscription_ids: tuple[str, ...]
    ) -> None: ...

    async def claim_runtime_event_deliveries(
        self, *, owner: str, now: datetime, lease_seconds: float, limit: int
    ) -> tuple[RuntimeEventDelivery, ...]: ...

    async def acknowledge_runtime_event_delivery(
        self, delivery: RuntimeEventDelivery, *, owner: str, now: datetime
    ) -> bool: ...

    async def retry_runtime_event_delivery(
        self, delivery: RuntimeEventDelivery, *, owner: str, now: datetime,
        retry_after_seconds: float, max_attempts: int,
    ) -> bool: ...


class RuntimeEventOutbox:
    """Persist first, then asynchronously deliver subscriber-specific events."""

    def __init__(
        self,
        subscribers: Iterable[tuple[str, RuntimeEventSubscriber]] = (),
        *,
        store: RuntimeEventDeliveryStore | None = None,
        max_queue: int = 256,
        lease_seconds: float = 30.0,
        max_attempts: int = 5,
    ) -> None:
        if max_queue < 1 or lease_seconds <= 0 or max_attempts < 1:
            raise ValueError("runtime event outbox limits are invalid")
        pairs = tuple(subscribers)
        by_subscription = {
            subscriber.subscription_id: subscriber for _, subscriber in pairs
        }
        if len(by_subscription) != len(pairs):
            raise ValueError("runtime event subscription ids must be unique")
        self._subscribers = by_subscription
        self._store = store
        self._queue: asyncio.Queue[RuntimeEvent] = asyncio.Queue(maxsize=max_queue)
        self._worker: asyncio.Task[None] | None = None
        self._wake = asyncio.Event()
        self._stopping = False
        self._started = False
        self._owner = f"runtime-outbox-{uuid4().hex}"
        self._lease_seconds = lease_seconds
        self._max_attempts = max_attempts

    async def start(self) -> None:
        if self._worker is None:
            self._stopping = False
            self._started = True
            self._worker = asyncio.create_task(
                self._run(), name="fleetops-runtime-event-delivery"
            )

    async def publish(self, event: object) -> None:
        if self._stopping or not isinstance(event, RuntimeEvent):
            return
        if self._worker is None:
            await self.start()
        if self._store is None:
            try:
                self._queue.put_nowait(event)
            except asyncio.QueueFull:
                return
            return
        await self._store.append_runtime_event(
            event, subscription_ids=self._subscription_ids(event)
        )
        self._wake.set()

    def _subscription_ids(self, event: RuntimeEvent) -> tuple[str, ...]:
        return tuple(
            subscription_id
            for subscription_id, subscriber in self._subscribers.items()
            if event.type.value in subscriber.event_types
        )

    async def _run(self) -> None:
        while not self._stopping:
            if self._store is None:
                await self._deliver_ephemeral()
                continue
            if await self._deliver_durable_batch():
                continue
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=0.25)
            except asyncio.TimeoutError:
                pass

    async def _deliver_ephemeral(self) -> None:
        try:
            event = await asyncio.wait_for(self._queue.get(), timeout=0.1)
        except asyncio.TimeoutError:
            return
        try:
            for subscription_id in self._subscription_ids(event):
                try:
                    await self._subscribers[subscription_id].handle(event)
                except Exception:
                    continue
        finally:
            self._queue.task_done()

    async def _deliver_durable_batch(self) -> bool:
        assert self._store is not None
        deliveries = await self._store.claim_runtime_event_deliveries(
            owner=self._owner, now=datetime.now(timezone.utc),
            lease_seconds=self._lease_seconds, limit=32,
        )
        for delivery in deliveries:
            subscriber = self._subscribers.get(delivery.subscription_id)
            if subscriber is None:
                await self._store.retry_runtime_event_delivery(
                    delivery, owner=self._owner, now=datetime.now(timezone.utc),
                    retry_after_seconds=0, max_attempts=1,
                )
                continue
            try:
                await subscriber.handle(delivery.event)
            except asyncio.CancelledError:
                raise
            except Exception:
                await self._store.retry_runtime_event_delivery(
                    delivery, owner=self._owner, now=datetime.now(timezone.utc),
                    retry_after_seconds=min(30.0, 2.0 ** delivery.attempts),
                    max_attempts=self._max_attempts,
                )
            else:
                await self._store.acknowledge_runtime_event_delivery(
                    delivery, owner=self._owner, now=datetime.now(timezone.utc)
                )
        return bool(deliveries)

    async def drain(self, timeout_seconds: float = 5.0) -> None:
        """Stop accepting work and make a bounded best effort to deliver it."""
        if not self._started and self._worker is None:
            return
        self._stopping = True
        self._wake.set()
        deadline = asyncio.get_running_loop().time() + max(0.01, timeout_seconds)
        if self._worker is not None:
            try:
                await asyncio.wait_for(
                    asyncio.shield(self._worker),
                    timeout=max(0.01, deadline - asyncio.get_running_loop().time()),
                )
            except asyncio.TimeoutError:
                self._worker.cancel()
                try:
                    await self._worker
                except asyncio.CancelledError:
                    pass
            self._worker = None

        if self._store is None:
            while not self._queue.empty() and asyncio.get_running_loop().time() < deadline:
                await self._deliver_ephemeral()
            self._started = False
            return

        while asyncio.get_running_loop().time() < deadline:
            if not await self._deliver_durable_batch():
                self._started = False
                return
        self._started = False


class RuntimeEventOutboxSink:
    """EventSink adapter. Callers may wrap it in BestEffortEventSink."""

    def __init__(self, outbox: RuntimeEventOutbox) -> None:
        self._outbox = outbox

    async def emit(self, event: object) -> None:
        await self._outbox.publish(event)
