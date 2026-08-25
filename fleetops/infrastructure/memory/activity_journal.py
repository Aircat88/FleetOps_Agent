"""Read-side journal for durable Memory activity cards."""

from __future__ import annotations

import asyncio
from datetime import datetime

from fleetops.domain.memory import MemoryActivity, MemoryActivityKind
from fleetops.infrastructure.memory.storage import MemoryStorage


class SQLiteMemoryActivityJournal:
    def __init__(self, storage: MemoryStorage) -> None:
        self._storage = storage

    async def list_activities(self, session_id: str) -> tuple[MemoryActivity, ...]:
        return await asyncio.to_thread(self._list_activities, session_id)

    def _list_activities(self, session_id: str) -> tuple[MemoryActivity, ...]:
        connection = self._storage.connect()
        try:
            rows = connection.execute(
                "SELECT * FROM memory_activity WHERE session_id=? ORDER BY created_at,activity_id",
                (session_id,),
            ).fetchall()
            return tuple(MemoryActivity(
                activity_id=str(row["activity_id"]), session_id=str(row["session_id"]),
                actor_id=str(row["actor_id"]), project_id=str(row["project_id"]),
                kind=MemoryActivityKind(str(row["kind"])), title=str(row["title"]),
                status=str(row["status"]), memory_id=row["memory_id"],
                candidate_id=row["candidate_id"],
                created_at=datetime.fromisoformat(str(row["created_at"])),
            ) for row in rows)
        finally:
            connection.close()
