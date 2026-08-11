"""A process-local FIFO of user prompts not yet submitted to a Session."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from uuid import uuid4


@dataclass(frozen=True, slots=True)
class QueuedTurn:
    queue_id: str
    text: str


class TurnQueue:
    def __init__(self) -> None:
        self._items: deque[QueuedTurn] = deque()
        self._closed = False

    @property
    def size(self) -> int:
        return len(self._items)

    @property
    def items(self) -> tuple[QueuedTurn, ...]:
        return tuple(self._items)

    def enqueue(self, text: str) -> QueuedTurn:
        value = text.strip()
        if self._closed:
            raise RuntimeError("turn queue is closed")
        if not value:
            raise ValueError("queued prompt must not be empty")
        item = QueuedTurn(f"q-{uuid4().hex}", value)
        self._items.append(item)
        return item

    def pop(self) -> QueuedTurn | None:
        return self._items.popleft() if self._items else None

    def remove(self, position: int) -> QueuedTurn | None:
        if position <= 0 or position > len(self._items):
            return None
        items = list(self._items)
        removed = items.pop(position - 1)
        self._items = deque(items)
        return removed

    def get(self, position: int) -> QueuedTurn | None:
        if position <= 0 or position > len(self._items):
            return None
        return tuple(self._items)[position - 1]

    def replace(self, position: int, text: str) -> QueuedTurn | None:
        value = text.strip()
        if not value:
            raise ValueError("queued prompt must not be empty")
        current = self.get(position)
        if current is None:
            return None
        items = list(self._items)
        replacement = QueuedTurn(current.queue_id, value)
        items[position - 1] = replacement
        self._items = deque(items)
        return replacement

    def close(self) -> tuple[QueuedTurn, ...]:
        self._closed = True
        discarded = tuple(self._items)
        self._items.clear()
        return discarded
