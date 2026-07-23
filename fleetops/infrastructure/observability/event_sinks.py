"""Local JSONL RuntimeEvent trace sink."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from fleetops.agent_runtime.events import EventSink, RuntimeEvent


class JsonlEventSink:
    def __init__(self, path: Path) -> None:
        self._path = path.resolve()
        self._lock = asyncio.Lock()

    async def emit(self, event: RuntimeEvent) -> None:
        line = json.dumps(event.to_dict(), ensure_ascii=False, sort_keys=True) + "\n"
        async with self._lock:
            await asyncio.to_thread(self._append_sync, line)

    def _append_sync(self, line: str) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(line)


class BestEffortEventSink:
    def __init__(self, sink: EventSink) -> None:
        self._sink = sink

    async def emit(self, event: RuntimeEvent) -> None:
        try:
            await self._sink.emit(event)
        except asyncio.CancelledError:
            raise
        except Exception:
            logging.getLogger(__name__).warning(
                "optional RuntimeEvent sink failed", exc_info=True
            )


class DiscardEventSink:
    async def emit(self, event: RuntimeEvent) -> None:
        del event
