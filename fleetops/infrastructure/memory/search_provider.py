"""Memory-specific scope adapter over the MemoryRepository."""

from __future__ import annotations

from datetime import datetime, timezone

from fleetops.application.ports.memory import MemoryHintPort, MemorySearchPort
from fleetops.application.ports.retrieval import RetrievalFilter, RetrievalIndexPort
from fleetops.domain.memory import MemoryHint, MemorySearchResult, MemoryScope
from fleetops.domain.project import ProjectAccessContext
from fleetops.infrastructure.memory.repository import SQLiteMemoryRepository


class MemorySearchProvider(MemorySearchPort, MemoryHintPort):
    def __init__(self, repository: SQLiteMemoryRepository, index: RetrievalIndexPort) -> None:
        self._repository = repository
        self._index = index

    async def search(
        self, access: ProjectAccessContext, query: str, *, limit: int = 5
    ) -> tuple[MemorySearchResult, ...]:
        if not query.strip() or limit <= 0:
            return ()
        hits = []
        if access.project_id:
            hits.extend(await self._index.query(
                namespace="memory", query=query,
                filters=RetrievalFilter(scope="project", project_id=access.project_id),
                limit=limit, deadline_ms=100, max_bytes=16 * 1024,
            ))
        hits.extend(await self._index.query(
            namespace="memory", query=query,
            filters=RetrievalFilter(scope="actor_private", actor_id=access.actor_id),
            limit=limit, deadline_ms=100, max_bytes=16 * 1024,
        ))
        ordered = tuple(item.entry_id for item in sorted(hits, key=lambda item: item.score, reverse=True))[:limit]
        values = await self._repository.index_results(access, ordered)
        by_id = {item.memory_id: item for item in values}
        return tuple(
            MemorySearchResult(
                memory_id=by_id[memory_id].memory_id,
                revision_id=by_id[memory_id].revision_id,
                title=by_id[memory_id].title,
                content=by_id[memory_id].content,
                applicable_conditions=by_id[memory_id].applicable_conditions,
                kind=by_id[memory_id].kind,
                scope=by_id[memory_id].scope,
                citation=by_id[memory_id].citation,
                score=next(hit.score for hit in hits if hit.entry_id == memory_id),
            )
            for memory_id in ordered if memory_id in by_id
        )

    async def search_hints(self, access: ProjectAccessContext, query: str, *, limit: int = 3) -> tuple[MemoryHint, ...]:
        results = await self.search(access, query, limit=limit)
        now = datetime.now(timezone.utc)
        hints: list[MemoryHint] = []
        for item in results:
            record = await self._repository.get_record(access, item.memory_id)
            age_days = 0
            if record and record.updated_at:
                age_days = max(0, (now - record.updated_at).days)
            hints.append(MemoryHint(
                memory_id=item.memory_id,
                revision_id=item.revision_id,
                title=item.title[:160],
                summary=item.content[:240],
                scope=item.scope,
                age_days=age_days,
                citation=item.citation,
            ))
        return tuple(hints)

    async def read(self, access: ProjectAccessContext, memory_id: str) -> MemorySearchResult | None:
        revision = await self._repository.get_active_revision(access, memory_id)
        if revision is None:
            return None
        await self._repository.record_used(access, memory_id)
        return MemorySearchResult(
            memory_id=memory_id,
            revision_id=revision.revision_id,
            title=revision.title,
            content=revision.content,
            applicable_conditions=revision.applicable_conditions,
            kind=revision.kind,
            scope=revision.scope,
            citation=revision.sources[0].citation if revision.sources else None,
            score=1.0,
        )

    async def hints(self, access: ProjectAccessContext, user_text: str, *, limit: int = 3, max_bytes: int = 1536) -> tuple[MemoryHint, ...]:
        result = await self.search_hints(access, user_text, limit=limit)
        used = 0
        bounded: list[MemoryHint] = []
        for item in result:
            size = len((item.title + item.summary).encode("utf-8"))
            if used + size > max_bytes:
                break
            used += size
            bounded.append(item)
        return tuple(bounded)
