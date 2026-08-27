"""Synchronous-durability append-only JSONL audit adapter."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

from fleetops.application.ports.audit import (
    AuditRecord,
    ControlledExecutionAuditRecord,
    LocalProcessAuditRecord,
    KnowledgeAuditRecord,
    PluginLifecycleAuditRecord,
    RunAuditRecord,
    SessionLifecycleAuditRecord,
    SessionRunAuditRecord,
)


class JsonlAuditPort:
    def __init__(self, path: Path) -> None:
        self._path = path.resolve()
        self._lock = asyncio.Lock()

    async def append(
        self,
        record: AuditRecord
        | RunAuditRecord
        | SessionRunAuditRecord
        | SessionLifecycleAuditRecord
        | ControlledExecutionAuditRecord
        | LocalProcessAuditRecord
        | PluginLifecycleAuditRecord
        | KnowledgeAuditRecord,
    ) -> None:
        line = record.model_dump_json() + "\n"
        async with self._lock:
            await asyncio.to_thread(self._append_sync, line)

    def _append_sync(self, line: str) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(line)
            stream.flush()
            os.fsync(stream.fileno())
