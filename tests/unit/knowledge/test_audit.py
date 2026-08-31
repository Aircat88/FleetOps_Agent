from __future__ import annotations

from datetime import datetime, timezone
import json
from types import SimpleNamespace

import pytest

from fleetops.application.ports.audit import KnowledgeAuditRecord
from fleetops.domain.knowledge import ExtractedKnowledgeSource, KnowledgeSourceSnapshot, SemanticBuildResult
from fleetops.infrastructure.knowledge.audit import KnowledgeAuditWriter
from fleetops.infrastructure.knowledge.index_worker import KnowledgeIndexWorker
from fleetops.infrastructure.knowledge.sqlite_repository import SQLiteKnowledgeRepository
from fleetops.infrastructure.audit.jsonl import JsonlAuditPort
from fleetops.testing.fake_ports import MemoryAuditPort


def record(**overrides) -> KnowledgeAuditRecord:
    values = {
        "event": "knowledge_import_completed",
        "occurred_at": datetime.now(timezone.utc),
        "project_id": "project-a",
        "status": "ready",
        "duration_ms": 12,
        "document_id": "kdoc_a",
        "result_document_ids": ("kdoc_a",),
    }
    values.update(overrides)
    return KnowledgeAuditRecord(**values)


class Source:
    async def extract(self, snapshot):
        return ExtractedKnowledgeSource(
            snapshot=snapshot, parser_id="utf8-text", parser_version="1",
            sections=(("段落 1", "", "发布前需要执行回滚检查。"),), text_sha256="b" * 64,
        )


class Semantic:
    async def build(self, project_id, generation_id, chunks):
        return SemanticBuildResult(
            generation_id, f"vector/{project_id}/{generation_id}", len(chunks), 1536,
            embedding_cache_hits=3, embedding_cache_misses=1,
        )

    async def build_for_profile(self, profile_id, project_id, generation_id, chunks):
        result = await self.build(project_id, generation_id, chunks)
        return SemanticBuildResult(
            result.generation_id, result.path_key, result.chunk_count, result.dimension,
            embedding_profile_id=profile_id,
            embedding_cache_hits=result.embedding_cache_hits,
            embedding_cache_misses=result.embedding_cache_misses,
        )

    async def invalidate_project(self, project_id):
        return None


class Hybrid:
    async def rebuild_for_chunks(self, chunks):
        return None

    async def rebuild(self, project_id):
        return None


class SearchFailure(RuntimeError):
    code = "private query text must never become an audit code"


class BrokenSearchRepository:
    async def active_generation(self, project_id):
        raise SearchFailure()


async def pending_job(repo: SQLiteKnowledgeRepository, *, idempotency_key: str):
    snapshot = KnowledgeSourceSnapshot(
        "a" * 64, "sources/a.bin", "text/markdown", 32, "manual.md", datetime.now(timezone.utc),
    )
    return await repo.create_import(
        SimpleNamespace(project_id="project-a"), source=snapshot, title="部署手册",
        replace_document_id=None, idempotency_key=idempotency_key,
        chunk_profile_id="kcp_512_64", embedding_profile_id="kep_test",
    )


@pytest.mark.asyncio
async def test_worker_records_sanitized_import_metrics(tmp_path) -> None:
    repo = SQLiteKnowledgeRepository(tmp_path / "knowledge")
    await repo.initialize()
    job = await pending_job(repo, idempotency_key="audit-import")
    port = MemoryAuditPort()
    worker = KnowledgeIndexWorker(
        repo, Source(), Semantic(), Hybrid(), KnowledgeAuditWriter(port),
        chunk_size_tokens=512, chunk_overlap_tokens=64, max_active_chunks=10_000,
    )
    await worker._process(job)

    audit = port.records[-1]
    assert isinstance(audit, KnowledgeAuditRecord)
    assert audit.event == "knowledge_import_completed"
    assert audit.project_id == "project-a" and audit.document_id == job.document_id
    assert audit.source_byte_count == 32 and audit.chunk_count == 1
    assert audit.embedding_cache_hits == 3 and audit.embedding_cache_misses == 1
    assert "query" not in audit.model_dump() and "content" not in audit.model_dump()


@pytest.mark.asyncio
async def test_audit_writer_degrades_without_blocking_processing() -> None:
    writer = KnowledgeAuditWriter(MemoryAuditPort(fail_on_event="knowledge_import_completed"))
    await writer.append(record())
    assert writer.error_code == "knowledge_audit_unavailable"


@pytest.mark.asyncio
async def test_audit_outage_does_not_change_a_completed_import(tmp_path) -> None:
    repo = SQLiteKnowledgeRepository(tmp_path / "knowledge")
    await repo.initialize()
    job = await pending_job(repo, idempotency_key="audit-outage")
    worker = KnowledgeIndexWorker(
        repo, Source(), Semantic(), Hybrid(),
        KnowledgeAuditWriter(MemoryAuditPort(fail_on_event="knowledge_import_completed")),
        chunk_size_tokens=512, chunk_overlap_tokens=64, max_active_chunks=10_000,
    )

    await worker._process(job)

    completed = await repo.job("project-a", job.job_id)
    assert completed is not None
    assert completed.status.value == "ready"
    document = await repo.document_detail("project-a", job.document_id)
    assert document is not None
    assert document[0].status.value == "ready"


def test_knowledge_audit_rejects_unknown_or_sensitive_fields() -> None:
    with pytest.raises(Exception):
        KnowledgeAuditRecord.model_validate({**record().model_dump(), "query": "private source text"})
    assert record(error_code="private query text").error_code == "knowledge_processing_failed"


@pytest.mark.asyncio
async def test_search_failure_records_only_a_safe_error_code() -> None:
    from fleetops.infrastructure.knowledge.hybrid_search import HybridKnowledgeSearch

    port = MemoryAuditPort()
    search = HybridKnowledgeSearch(
        BrokenSearchRepository(), object(), object(), audit=KnowledgeAuditWriter(port),
    )
    with pytest.raises(SearchFailure):
        await search.search(SimpleNamespace(project_id="project-a"), "private query text")

    audit = port.records[-1]
    assert audit.event == "knowledge_search_failed"
    assert audit.error_code == "knowledge_search_failed"
    assert "private" not in audit.model_dump_json()


@pytest.mark.asyncio
async def test_jsonl_audit_uses_the_shared_append_only_format(tmp_path) -> None:
    path = tmp_path / "audit.jsonl"
    await JsonlAuditPort(path).append(record())
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["event"] == "knowledge_import_completed"
    assert stored["project_id"] == "project-a"
    assert "query" not in stored and "content" not in stored
