"""Recoverable persistent Knowledge import worker."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
from time import perf_counter
from uuid import uuid4

from llama_index.core.node_parser import SentenceSplitter

from fleetops.application.ports.audit import KnowledgeAuditRecord
from fleetops.domain.knowledge import KnowledgeChunk, stable_chunk_id, stable_section_id
from fleetops.infrastructure.knowledge.audit import KnowledgeAuditWriter
from fleetops.infrastructure.knowledge.sqlite_repository import KnowledgeRepositoryError, SQLiteKnowledgeRepository
from fleetops.infrastructure.knowledge.source_adapter import KnowledgeSourceError


class KnowledgeIndexWorker:
    def __init__(self, repository: SQLiteKnowledgeRepository, source, semantic, hybrid, audit: KnowledgeAuditWriter, *, chunk_size_tokens: int, chunk_overlap_tokens: int, max_active_chunks: int) -> None:
        self._repository = repository
        self._source = source
        self._semantic = semantic
        self._hybrid = hybrid
        self._audit = audit
        self._chunk_size = chunk_size_tokens
        self._chunk_overlap = chunk_overlap_tokens
        self._max_active_chunks = max_active_chunks
        self._task: asyncio.Task[None] | None = None
        self._stopping = asyncio.Event()
        self._wake = asyncio.Event()
        self._worker_id = "knowledge-worker-" + uuid4().hex

    async def start(self) -> None:
        if self._task is None:
            self._stopping.clear(); self._task = asyncio.create_task(self._run(), name="fleetops-knowledge-index")
        self._wake.set()

    async def close(self) -> None:
        self._stopping.set(); self._wake.set()
        if self._task is not None:
            await self._task; self._task = None

    def notify(self) -> None:
        self._wake.set()

    async def _run(self) -> None:
        while not self._stopping.is_set():
            projection = await self._repository.claim_projection_rebuild(self._worker_id, lease_seconds=30)
            if projection is not None:
                await self._process_projection(*projection)
                continue
            job = await self._repository.claim_job(self._worker_id, lease_seconds=30)
            if job is None:
                self._wake.clear()
                try: await asyncio.wait_for(self._wake.wait(), timeout=2.0)
                except TimeoutError: pass
                continue
            await self._process(job)

    async def _process(self, job) -> None:
        stored = False
        started = perf_counter()
        snapshot = None
        extracted = None
        chunks: tuple[KnowledgeChunk, ...] = ()
        result = None
        fts_ready = False
        try:
            await self._repository.update_job(job.job_id, stage="extracting", status="running", progress=10)
            snapshot = await self._repository.pending_version_source(job)
            extracted = await self._source.extract(snapshot)
            await self._repository.update_job(job.job_id, stage="chunking", status="running", progress=30)
            document_title, version_no = await self._repository.pending_document_metadata(job.project_id, job.document_id, job.version_id)
            chunks = self._chunks(job, extracted, document_title, version_no)
            if not chunks:
                raise KnowledgeRepositoryError("knowledge_text_empty")
            await self._repository.store_extraction(job, extracted, chunks)
            stored = True
            generation_chunks, expected_content_revision = await self._repository.generation_input(job.project_id, job.version_id)
            fts_chunks = await self._repository.staged_fts_chunks(job.project_id, job.version_id)
            if len(generation_chunks) > self._max_active_chunks:
                raise KnowledgeRepositoryError("knowledge_capacity_exceeded", "This import would exceed the project knowledge capacity.")
            await self._repository.update_job(job.job_id, stage="lexical_indexing", status="running", progress=50)
            await self._hybrid.rebuild_for_chunks(fts_chunks)
            fts_ready = True
            await self._repository.update_job(job.job_id, stage="embedding", status="running", progress=65)
            generation_id = "kgen_" + uuid4().hex
            embedding_profile_id = await self._repository.embedding_profile_for_version(job.version_id)
            result = await self._semantic.build_for_profile(
                embedding_profile_id, job.project_id, generation_id, generation_chunks
            )
            await self._repository.add_generation(result, job.project_id)
            # Semantic generation is complete before FTS replacement; old authority stays active
            # until the repository's publish transaction below.
            await self._repository.update_job(job.job_id, stage="publishing", status="running", progress=90)
            await self._repository.publish_version(
                job.project_id, job.version_id, generation_id,
                expected_content_revision=expected_content_revision,
            )
            await self._record_import(job, "knowledge_import_completed", "ready", "publishing", started, snapshot, extracted, chunks, result)
        except (KnowledgeSourceError, KnowledgeRepositoryError) as exc:
            code = exc.code
            if code in {"semantic_unavailable", "embedding_dimension_invalid", "embedding_response_invalid"}:
                try:
                    if not fts_ready:
                        raise KnowledgeRepositoryError("knowledge_fts_unavailable")
                    await self._repository.publish_version(job.project_id, job.version_id, None)
                    await self._repository.update_job(job.job_id, stage="embedding", status="retry", progress=70, error_code=code, retry=True)
                    await self._record_import(job, "knowledge_import_degraded", "degraded", "embedding", started, snapshot, extracted, chunks, result, code)
                except Exception:
                    await self._repository.update_job(job.job_id, stage="embedding", status="failed", progress=70, error_code=code, retry=True)
                    await self._record_import(job, "knowledge_import_failed", "failed", "embedding", started, snapshot, extracted, chunks, result, code)
            elif code == "knowledge_generation_stale":
                try:
                    # The document authority is still valid, but its vector snapshot
                    # was built before another project mutation. Publish keyword search
                    # and let the durable project projection job build a coherent vector.
                    await self._repository.publish_version(job.project_id, job.version_id, None)
                    await self._repository.schedule_projection_rebuild(job.project_id, reason="generation_stale")
                    self.notify()
                    await self._record_import(job, "knowledge_import_degraded", "degraded", "publishing", started, snapshot, extracted, chunks, result, code)
                except Exception:
                    await self._repository.update_job(job.job_id, stage="publishing", status="retry", progress=90, error_code=code, retry=True)
                    await self._record_import(job, "knowledge_import_failed", "failed", "publishing", started, snapshot, extracted, chunks, result, code)
            else:
                retry = code == "knowledge_fts_unavailable"
                if retry:
                    await self._repository.update_job(
                        job.job_id, stage="lexical_indexing", status="retry", progress=50,
                        error_code=code, retry=True,
                    )
                else:
                    await self._repository.fail_job(job.job_id, stage="extracting", error_code=code)
                await self._record_import(job, "knowledge_import_failed", "failed", "lexical_indexing" if retry else "extracting", started, snapshot, extracted, chunks, result, code)
        except Exception:
            # Provider and persistence libraries do not share our exception taxonomy.
            # Once authority and FTS can be published, retain keyword retrieval instead
            # of leaving an already-extracted document invisible behind a generic retry.
            if stored and fts_ready:
                try:
                    await self._repository.publish_version(job.project_id, job.version_id, None)
                    await self._repository.update_job(job.job_id, stage="embedding", status="retry", progress=70, error_code="semantic_unavailable", retry=True)
                    await self._record_import(job, "knowledge_import_degraded", "degraded", "embedding", started, snapshot, extracted, chunks, result, "semantic_unavailable")
                    return
                except Exception:
                    pass
            if stored:
                await self._repository.update_job(job.job_id, stage="embedding", status="retry", progress=70, error_code="knowledge_index_failed", retry=True)
                await self._record_import(job, "knowledge_import_failed", "failed", "embedding", started, snapshot, extracted, chunks, result, "knowledge_index_failed")
            else:
                await self._repository.fail_job(job.job_id, stage="extracting", error_code="knowledge_index_failed")
                await self._record_import(job, "knowledge_import_failed", "failed", "extracting", started, snapshot, extracted, chunks, result, "knowledge_index_failed")

    async def _process_projection(
        self, project_id: str, content_revision: int, embedding_profile_id: str | None
    ) -> None:
        """Rebuild a project vector generation from authoritative active chunks."""
        started = perf_counter()
        chunks: tuple[KnowledgeChunk, ...] = ()
        result = None
        generation_id = None
        try:
            # Content revision is checked again by the repository before publishing,
            # so a concurrent archive/import cannot make this snapshot authoritative.
            await self._semantic.invalidate_project(project_id)
            chunks = await self._repository.list_active_chunks(project_id)
            await self._hybrid.rebuild(project_id)
            if chunks:
                generation_id = "kgen_" + uuid4().hex
                result = (
                    await self._semantic.build_for_profile(
                        embedding_profile_id, project_id, generation_id, chunks
                    )
                    if embedding_profile_id
                    else await self._semantic.build(project_id, generation_id, chunks)
                )
                await self._repository.add_generation(result, project_id)
                await self._repository.publish_generation(
                    project_id, generation_id, expected_content_revision=content_revision,
                )
            else:
                await self._repository.mark_project_indexed_empty(
                    project_id, expected_content_revision=content_revision,
                )
            await self._repository.complete_projection_rebuild(project_id, content_revision, self._worker_id)
            await self._audit.append(KnowledgeAuditRecord(
                event="knowledge_projection_completed", occurred_at=datetime.now(timezone.utc),
                project_id=project_id, status="ready", stage="publishing", generation_id=generation_id,
                duration_ms=_elapsed(started), chunk_count=len(chunks), token_count=sum(item.token_count for item in chunks),
                embedding_cache_hits=result.embedding_cache_hits if result else None,
                embedding_cache_misses=result.embedding_cache_misses if result else None,
            ))
        except KnowledgeRepositoryError as exc:
            await self._repository.retry_projection_rebuild(
                project_id, content_revision, self._worker_id, error_code=exc.code,
            )
            await self._record_projection_failure(project_id, started, chunks, result, generation_id, exc.code)
        except Exception:
            await self._repository.retry_projection_rebuild(
                project_id, content_revision, self._worker_id, error_code="knowledge_index_failed",
            )
            await self._record_projection_failure(project_id, started, chunks, result, generation_id, "knowledge_index_failed")

    async def _record_import(self, job, event: str, status: str, stage: str, started: float, snapshot, extracted, chunks: tuple[KnowledgeChunk, ...], result, error_code: str | None = None) -> None:
        await self._audit.append(KnowledgeAuditRecord(
            event=event, occurred_at=datetime.now(timezone.utc), project_id=job.project_id,
            status=status, stage=stage, job_id=job.job_id, document_id=job.document_id,
            version_id=job.version_id, generation_id=result.generation_id if result else None,
            duration_ms=_elapsed(started), source_byte_count=snapshot.byte_count if snapshot else None,
            extracted_character_count=sum(len(value[2]) for value in extracted.sections) if extracted else None,
            token_count=sum(item.token_count for item in chunks), chunk_count=len(chunks),
            embedding_cache_hits=result.embedding_cache_hits if result else None,
            embedding_cache_misses=result.embedding_cache_misses if result else None,
            result_document_ids=(job.document_id,), semantic_unavailable=status != "ready", error_code=error_code,
        ))

    async def _record_projection_failure(self, project_id: str, started: float, chunks: tuple[KnowledgeChunk, ...], result, generation_id: str | None, error_code: str) -> None:
        await self._audit.append(KnowledgeAuditRecord(
            event="knowledge_projection_failed", occurred_at=datetime.now(timezone.utc),
            project_id=project_id, status="failed", stage="embedding", generation_id=generation_id,
            duration_ms=_elapsed(started), chunk_count=len(chunks), token_count=sum(item.token_count for item in chunks),
            embedding_cache_hits=result.embedding_cache_hits if result else None,
            embedding_cache_misses=result.embedding_cache_misses if result else None,
            error_code=error_code,
        ))

    def _chunks(self, job, extracted, document_title: str, version_no: int) -> tuple[KnowledgeChunk, ...]:
        splitter = SentenceSplitter.from_defaults(
            chunk_size=self._chunk_size, chunk_overlap=self._chunk_overlap,
            paragraph_separator="\n\n", include_metadata=False, include_prev_next_rel=False,
        )
        output: list[KnowledgeChunk] = []
        for section_ordinal, (_location, _heading, text) in enumerate(extracted.sections):
            section_id = stable_section_id(job.version_id, section_ordinal)
            for value in splitter.split_text(text):
                content = value.strip()
                if not content:
                    continue
                ordinal = len(output)
                digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
                output.append(KnowledgeChunk(
                    chunk_id=stable_chunk_id(job.version_id, section_id, ordinal, content), citation_id="kc_" + uuid4().hex,
                    project_id=job.project_id, document_id=job.document_id, version_id=job.version_id,
                    version_no=version_no, section_id=section_id, ordinal=ordinal, title=document_title, location_label=_location,
                    text=content, text_sha256=digest, token_count=len(content.split()),
                    previous_chunk_id=None, next_chunk_id=None,
                ))
        # relationship references are deterministic and only connect chunks in this version.
        return tuple(replace(
            item,
            previous_chunk_id=output[index - 1].chunk_id if index else None,
            next_chunk_id=output[index + 1].chunk_id if index + 1 < len(output) else None,
        ) for index, item in enumerate(output))


def _elapsed(started: float) -> int:
    return int((perf_counter() - started) * 1000)
