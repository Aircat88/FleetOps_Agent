from __future__ import annotations

from types import SimpleNamespace

import pytest

from fleetops.domain.knowledge import (
    ExtractedKnowledgeSource, KnowledgeChunk, KnowledgeSourceSnapshot, SemanticBuildResult,
    stable_chunk_id, stable_section_id,
)
from fleetops.infrastructure.knowledge.hybrid_search import HybridKnowledgeSearch
from fleetops.infrastructure.knowledge.audit import KnowledgeAuditWriter
from fleetops.infrastructure.knowledge.sqlite_repository import SQLiteKnowledgeRepository
from fleetops.infrastructure.retrieval.index_provider import SQLiteFTS5IndexProvider
from fleetops.testing.fake_ports import MemoryAuditPort


def access(project_id: str):
    return SimpleNamespace(project_id=project_id, actor_id="actor-a")


async def imported(repo: SQLiteKnowledgeRepository, project_id: str, *, text: str, title: str = "部署手册", source_marker: str | None = None):
    snapshot = KnowledgeSourceSnapshot(
        source_sha256=((source_marker or project_id[0]) * 64), storage_key=f"sources/{project_id}-{source_marker or project_id[0]}.bin",
        media_type="text/plain", byte_count=len(text.encode()), display_name=f"{project_id}.txt",
        created_at=__import__("datetime").datetime.now(__import__("datetime").timezone.utc),
    )
    job = await repo.create_import(
        access(project_id), source=snapshot, title=title, replace_document_id=None,
        idempotency_key=f"import-{project_id}-{source_marker or project_id[0]}", chunk_profile_id="kcp_512_64", embedding_profile_id="kep_test",
    )
    section_id = stable_section_id(job.version_id, 0)
    chunk = KnowledgeChunk(
        chunk_id=stable_chunk_id(job.version_id, section_id, 0, text), citation_id=f"kc_{project_id}_{source_marker or project_id[0]}_citation_123456",
        project_id=project_id, document_id=job.document_id, version_id=job.version_id, version_no=1,
        section_id=section_id, ordinal=0, title=title, location_label="段落 1", text=text,
        text_sha256="a" * 64, token_count=4,
    )
    extracted = ExtractedKnowledgeSource(snapshot, "utf8-text", "1", (("段落 1", "", text),), "b" * 64)
    await repo.store_extraction(job, extracted, (chunk,))
    return job, chunk


@pytest.mark.asyncio
async def test_hybrid_projection_rebuild_preserves_other_projects_and_rechecks_scope(tmp_path) -> None:
    repo = SQLiteKnowledgeRepository(tmp_path / "knowledge")
    await repo.initialize()
    first, _ = await imported(repo, "project-a", text="部署步骤包含蓝绿发布和回滚检查。")
    second, _ = await imported(repo, "project-b", text="部署步骤只允许金丝雀发布。")
    await repo.publish_version("project-a", first.version_id, None)
    await repo.publish_version("project-b", second.version_id, None)
    index = SQLiteFTS5IndexProvider(tmp_path / "knowledge" / "retrieval.sqlite3", namespace="knowledge")
    audit = MemoryAuditPort()
    search = HybridKnowledgeSearch(repo, index, semantic=object(), audit=KnowledgeAuditWriter(audit))
    await search.initialize()
    await search.rebuild("project-a")
    a_hits, a_degraded = await search.search(access("project-a"), "蓝绿发布")
    b_hits, b_degraded = await search.search(access("project-b"), "蓝绿发布")
    assert a_degraded is True and b_degraded is True
    assert len(a_hits) == 1
    assert a_hits[0].title == "部署手册"
    assert b_hits == ()
    event = audit.records[0]
    assert event.event == "knowledge_search_completed"
    assert event.result_document_ids == (first.document_id,)
    assert "query" not in event.model_dump()


@pytest.mark.asyncio
async def test_archive_hides_search_but_keeps_current_project_citation_readable(tmp_path) -> None:
    repo = SQLiteKnowledgeRepository(tmp_path / "knowledge")
    await repo.initialize()
    job, chunk = await imported(repo, "project-a", text="事故响应手册要求先冻结变更。")
    await repo.add_generation(SemanticBuildResult("kgen_test", "vector/test/kgen_test", 1, 1536), "project-a")
    await repo.publish_version("project-a", job.version_id, "kgen_test")
    assert await repo.read_citation("project-b", chunk.citation_id) is None
    await repo.archive("project-a", job.document_id)
    assert await repo.list_active_chunks("project-a") == ()
    read = await repo.read_citation("project-a", chunk.citation_id)
    assert read is not None
    assert "冻结变更" in read.content


@pytest.mark.asyncio
async def test_replacement_keeps_old_active_version_searchable_until_publish_or_failure(tmp_path) -> None:
    repo = SQLiteKnowledgeRepository(tmp_path / "knowledge")
    await repo.initialize()
    original, _ = await imported(repo, "project-a", text="旧版规定执行蓝绿发布。")
    await repo.publish_version("project-a", original.version_id, None)
    snapshot = await repo.pending_version_source(original)
    replacement = await repo.create_import(
        access("project-a"), source=snapshot, title="部署手册", replace_document_id=original.document_id,
        idempotency_key="replace-project-a", chunk_profile_id="kcp_512_64", embedding_profile_id="kep_test",
    )
    active = await repo.list_active_chunks("project-a")
    assert len(active) == 1
    assert active[0].version_id == original.version_id
    await repo.fail_job(replacement.job_id, stage="extracting", error_code="knowledge_text_empty")
    document = (await repo.document_detail("project-a", original.document_id))[0]
    assert document.status.value == "degraded"
    assert (await repo.list_active_chunks("project-a"))[0].version_id == original.version_id


@pytest.mark.asyncio
async def test_failed_document_exposes_its_latest_safe_error_code(tmp_path) -> None:
    repo = SQLiteKnowledgeRepository(tmp_path / "knowledge")
    await repo.initialize()
    snapshot = KnowledgeSourceSnapshot(
        "a" * 64, "sources/manual.pdf", "application/pdf", 256, "manual.pdf",
        __import__("datetime").datetime.now(__import__("datetime").timezone.utc),
    )
    job = await repo.create_import(
        access("project-a"), source=snapshot, title="操作手册", replace_document_id=None,
        idempotency_key="failed-pdf", chunk_profile_id="kcp_512_64", embedding_profile_id="kep_test",
    )
    await repo.fail_job(job.job_id, stage="extracting", error_code="knowledge_pdf_parser_unavailable")

    document = (await repo.list_documents("project-a"))[0]
    detail = await repo.document_detail("project-a", job.document_id)

    assert document.status.value == "failed"
    assert document.last_error_code == "knowledge_pdf_parser_unavailable"
    assert detail is not None and detail[0].last_error_code == "knowledge_pdf_parser_unavailable"


@pytest.mark.asyncio
async def test_purge_removes_an_active_document_and_releases_its_duplicate_record(tmp_path) -> None:
    repo = SQLiteKnowledgeRepository(tmp_path / "knowledge")
    await repo.initialize()
    job, _ = await imported(repo, "project-a", text="删除后不应再被当前项目检索。")
    await repo.publish_version("project-a", job.version_id, None)

    await repo.purge("project-a", job.document_id)

    assert await repo.list_documents("project-a") == ()
    assert await repo.duplicate_document_id("project-a", "a" * 64) is None


@pytest.mark.asyncio
async def test_rebuild_uses_latest_failed_version_when_no_active_version_exists(tmp_path) -> None:
    repo = SQLiteKnowledgeRepository(tmp_path / "knowledge")
    await repo.initialize()
    job, _ = await imported(repo, "project-a", text="失败后仍可重建的资料。")
    await repo.fail_job(job.job_id, stage="extracting", error_code="knowledge_extraction_failed")

    rebuilt = await repo.rebuild("project-a", job.document_id, idempotency_key="rebuild-failed")

    assert rebuilt.document_id == job.document_id
    assert rebuilt.version_id != job.version_id
    assert rebuilt.status.value == "queued"


@pytest.mark.asyncio
async def test_archive_queues_coherent_project_generation_rebuild(tmp_path) -> None:
    repo = SQLiteKnowledgeRepository(tmp_path / "knowledge")
    await repo.initialize()
    first, _ = await imported(repo, "project-a", text="第一份操作手册。", title="第一份")
    second, _ = await imported(repo, "project-a", text="第二份操作手册。", title="第二份", source_marker="q")
    await repo.publish_version("project-a", first.version_id, None)
    await repo.publish_version("project-a", second.version_id, None)

    await repo.archive("project-a", first.document_id)
    await repo.schedule_projection_rebuild("project-a", reason="archive")
    claimed = await repo.claim_projection_rebuild("worker-a", lease_seconds=30)
    assert claimed is not None
    project_id, revision, embedding_profile_id = claimed
    assert project_id == "project-a"
    assert embedding_profile_id is None
    assert len(await repo.list_active_chunks(project_id)) == 1

    result = SemanticBuildResult("kgen_rebuilt", "vector/project-a/kgen_rebuilt", 1, 1536)
    await repo.add_generation(result, project_id)
    await repo.publish_generation(project_id, result.generation_id, expected_content_revision=revision)
    await repo.complete_projection_rebuild(project_id, revision, "worker-a")

    active = await repo.active_generation(project_id)
    assert active is not None
    assert active.generation_id == result.generation_id


@pytest.mark.asyncio
async def test_profile_change_rebuilds_one_coherent_project_generation(tmp_path) -> None:
    repo = SQLiteKnowledgeRepository(tmp_path / "knowledge")
    await repo.initialize()
    original, _ = await imported(repo, "project-a", text="旧 profile 的部署步骤。")
    await repo.publish_version("project-a", original.version_id, None)

    required = await repo.projects_requiring_profile_rebuild("kep_changed")
    assert required == ("project-a",)
    await repo.schedule_projection_rebuild(
        "project-a", reason="embedding_profile:kep_changed",
        embedding_profile_id="kep_changed",
    )
    claimed = await repo.claim_projection_rebuild("worker-a", lease_seconds=30)
    assert claimed is not None
    project_id, revision, embedding_profile_id = claimed
    assert embedding_profile_id == "kep_changed"

    result = SemanticBuildResult(
        "kgen_changed", "vector/project-a/kgen_changed", 1, 1536, "kep_changed"
    )
    await repo.add_generation(result, project_id)
    await repo.publish_generation(project_id, result.generation_id, expected_content_revision=revision)
    await repo.complete_projection_rebuild(project_id, revision, "worker-a")

    document, versions, _, _ = await repo.document_detail("project-a", original.document_id)
    assert document.active_version_id == original.version_id
    assert len(versions) == 1
    assert await repo.projects_requiring_profile_rebuild("kep_changed") == ()


@pytest.mark.asyncio
async def test_document_chunk_count_is_exact_when_detail_previews_are_bounded(tmp_path) -> None:
    repo = SQLiteKnowledgeRepository(tmp_path / "knowledge")
    await repo.initialize()
    snapshot = KnowledgeSourceSnapshot(
        "a" * 64, "sources/stats.bin", "text/plain", 5_000, "stats.txt",
        __import__("datetime").datetime.now(__import__("datetime").timezone.utc),
    )
    job = await repo.create_import(
        access("project-a"), source=snapshot, title="统计手册", replace_document_id=None,
        idempotency_key="stats-import", chunk_profile_id="kcp_512_64", embedding_profile_id="kep_test",
    )
    sections = tuple((f"段落 {index}", "", f"第 {index} 条发布规则") for index in range(101))
    chunks = tuple(KnowledgeChunk(
        chunk_id=stable_chunk_id(job.version_id, stable_section_id(job.version_id, index), 0, text),
        citation_id=f"kc_stats_{index:03d}_citation", project_id="project-a", document_id=job.document_id,
        version_id=job.version_id, version_no=1, section_id=stable_section_id(job.version_id, index),
        ordinal=index, title="统计手册", location_label=location, text=text, text_sha256=f"{index:064x}", token_count=4,
    ) for index, (location, _, text) in enumerate(sections))
    await repo.store_extraction(job, ExtractedKnowledgeSource(snapshot, "utf8-text", "1", sections, "b" * 64), chunks)
    await repo.publish_version("project-a", job.version_id, None)

    document = (await repo.list_documents("project-a"))[0]
    detail = await repo.document_detail("project-a", job.document_id)
    assert document.chunk_count == 101
    assert detail is not None and detail[0].chunk_count == 101
    assert len(detail[2]) == 100
