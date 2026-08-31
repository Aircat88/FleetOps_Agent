"""Bounded FTS plus LlamaIndex retrieval with deterministic RRF fusion."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from time import perf_counter

from fleetops.application.ports.audit import KnowledgeAuditRecord
from fleetops.domain.knowledge import KnowledgeChunk, KnowledgeHit
from fleetops.infrastructure.knowledge.audit import KnowledgeAuditWriter
from fleetops.infrastructure.knowledge.sqlite_repository import KnowledgeRepositoryError, SQLiteKnowledgeRepository
from fleetops.infrastructure.retrieval.index_provider import SQLiteFTS5IndexProvider
from fleetops.application.ports.retrieval import RetrievalEntry, RetrievalFilter


class HybridKnowledgeSearch:
    def __init__(self, repository: SQLiteKnowledgeRepository, lexical: SQLiteFTS5IndexProvider, semantic, *, audit: KnowledgeAuditWriter, lexical_candidates: int = 20, semantic_candidates: int = 20, final_results: int = 5, rrf_k: int = 60) -> None:
        self._repository = repository
        self._lexical = lexical
        self._semantic = semantic
        self._audit = audit
        self._lexical_candidates = lexical_candidates
        self._semantic_candidates = semantic_candidates
        self._final_results = final_results
        self._rrf_k = rrf_k

    async def initialize(self) -> None:
        await self._lexical.initialize()

    async def rebuild(self, project_id: str) -> None:
        # SQLiteFTS5IndexProvider rebuilds a physical table. Rebuilding the complete
        # active Knowledge projection is the correct ownership boundary: rebuilding
        # one project must never discard lexical entries owned by another project.
        del project_id
        await self.rebuild_for_chunks(await self._repository.list_all_active_chunks())

    async def rebuild_for_chunks(self, chunks: tuple[KnowledgeChunk, ...]) -> None:
        # The shared provider remains a projection. Every write carries project metadata,
        # and authoritative SQLite rechecks it before results reach a Tool.
        if self._lexical.degraded:
            raise KnowledgeRepositoryError("knowledge_fts_unavailable")
        active_entries = tuple(
            RetrievalEntry(
                entry_id=item.chunk_id, namespace="knowledge",
                title=(item.title + (f" / {item.location_label}" if item.location_label else ""))[:1024],
                text=item.text, metadata={"scope": "project", "project_id": item.project_id,
                                          "document_id": item.document_id, "version_id": item.version_id,
                                          "location": item.location_label},
            ) for item in chunks
        )
        await self._lexical.rebuild(active_entries)

    async def search(self, access, query: str, *, limit: int = 5) -> tuple[tuple[KnowledgeHit, ...], bool]:
        project_id = access.project_id
        started = perf_counter()
        try:
            generation = await self._repository.active_generation(project_id)
            lexical_task = asyncio.wait_for(self._lexical.query(
                namespace="knowledge", query=query[:512], filters=RetrievalFilter(scope="project", project_id=project_id),
                limit=self._lexical_candidates, deadline_ms=8_000, max_bytes=64 * 1024,
            ), timeout=8.5)
            semantic_unavailable = generation is None
            if generation is None:
                semantic_task = asyncio.sleep(0, result=())
            else:
                semantic_task = asyncio.wait_for(
                    self._semantic.query_for_profile(
                        generation.embedding_profile_id, project_id,
                        generation.generation_id, query[:512], self._semantic_candidates,
                    ),
                    timeout=8.0,
                )
            lexical_result, semantic_result = await asyncio.gather(lexical_task, semantic_task, return_exceptions=True)
            lexical_ids: tuple[str, ...] = ()
            semantic_ids: tuple[str, ...] = ()
            if isinstance(lexical_result, Exception):
                lexical_result = ()
            else:
                lexical_ids = tuple(item.entry_id for item in lexical_result)
            if isinstance(semantic_result, Exception):
                semantic_unavailable = True
            else:
                semantic_ids = tuple(item.chunk_id for item in semantic_result)
            score: dict[str, float] = {}
            reasons: dict[str, list[str]] = {}
            for rank, chunk_id in enumerate(lexical_ids, 1):
                score[chunk_id] = score.get(chunk_id, 0.0) + 1 / (self._rrf_k + rank)
                reasons.setdefault(chunk_id, []).append("keyword")
            for rank, chunk_id in enumerate(semantic_ids, 1):
                score[chunk_id] = score.get(chunk_id, 0.0) + 1 / (self._rrf_k + rank)
                reasons.setdefault(chunk_id, []).append("semantic")
            candidate_ids = tuple(score)
            chunks = await self._repository.chunks_by_ids(project_id, candidate_ids, active_only=True)
            ordered = sorted(chunks, key=lambda value: (-score[value.chunk_id], value.document_id, value.version_no, value.ordinal))[:min(limit, self._final_results)]
            hits = tuple(KnowledgeHit(
                citation_id=item.citation_id,
                citation=f"[知识库：{item.title} v{item.version_no} · {item.location_label}]",
                title=item.title, version=item.version_no, location=item.location_label,
                snippet=_snippet(item.text), match_reasons=tuple(reasons[item.chunk_id]), score=score[item.chunk_id],
            ) for item in ordered)
            await self._record_search(project_id, started, "knowledge_search_completed", "success", ordered, semantic_unavailable)
            return hits, semantic_unavailable
        except Exception:
            await self._record_search(project_id, started, "knowledge_search_failed", "failed", (), True, "knowledge_search_failed")
            raise

    async def _record_search(self, project_id: str, started: float, event: str, status: str, chunks: tuple[KnowledgeChunk, ...] | list[KnowledgeChunk], semantic_unavailable: bool, error_code: str | None = None) -> None:
        document_ids = tuple(dict.fromkeys(item.document_id for item in chunks))
        await self._audit.append(KnowledgeAuditRecord(
            event=event, occurred_at=datetime.now(timezone.utc), project_id=project_id,
            status=status, stage="hybrid_search", duration_ms=int((perf_counter() - started) * 1000),
            result_document_ids=document_ids, semantic_unavailable=semantic_unavailable, error_code=error_code,
        ))


def _snippet(value: str) -> str:
    encoded = value.strip().encode("utf-8")[:600]
    text = encoded.decode("utf-8", "ignore")
    return text + ("..." if len(value.encode("utf-8")) > len(encoded) else "")
