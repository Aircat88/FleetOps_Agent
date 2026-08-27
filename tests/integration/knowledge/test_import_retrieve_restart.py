from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from llama_index.core.embeddings import MockEmbedding

from fleetops.config.application import KnowledgeEmbeddingSettings
from fleetops.domain.knowledge import (
    ExtractedKnowledgeSource,
    KnowledgeChunk,
    KnowledgeSourceSnapshot,
    stable_chunk_id,
    stable_section_id,
)
from fleetops.infrastructure.knowledge.hybrid_search import HybridKnowledgeSearch
from fleetops.infrastructure.knowledge.audit import KnowledgeAuditWriter
from fleetops.infrastructure.knowledge.llama_index_adapter import LlamaIndexSemanticIndex
from fleetops.infrastructure.knowledge.sqlite_repository import SQLiteKnowledgeRepository
from fleetops.infrastructure.retrieval.index_provider import SQLiteFTS5IndexProvider
from fleetops.testing.fake_ports import MemoryAuditPort


@pytest.mark.asyncio
async def test_published_generation_survives_repository_and_index_restart(tmp_path) -> None:
    root = tmp_path / "knowledge"
    repo = SQLiteKnowledgeRepository(root)
    await repo.initialize()
    access = SimpleNamespace(project_id="project-a", actor_id="actor-a")
    source = KnowledgeSourceSnapshot("a" * 64, "sources/a.bin", "text/markdown", 20, "部署手册.md", datetime.now(timezone.utc))
    job = await repo.create_import(
        access, source=source, title="部署手册", replace_document_id=None,
        idempotency_key="restart-import", chunk_profile_id="kcp_512_64", embedding_profile_id="kep_test",
    )
    section_id = stable_section_id(job.version_id, 0)
    text = "蓝绿发布前必须完成回滚检查。"
    chunk = KnowledgeChunk(
        chunk_id=stable_chunk_id(job.version_id, section_id, 0, text), citation_id="kc_restart_citation_123456",
        project_id="project-a", document_id=job.document_id, version_id=job.version_id, version_no=1,
        section_id=section_id, ordinal=0, title="部署手册", location_label="标题路径 / 发布",
        text=text, text_sha256="b" * 64, token_count=8,
    )
    await repo.store_extraction(job, ExtractedKnowledgeSource(source, "utf8-text", "1", (("标题路径 / 发布", "发布", text),), "c" * 64), (chunk,))

    settings = KnowledgeEmbeddingSettings(_env_file=None)
    adapter = LlamaIndexSemanticIndex(repo, root, settings, embedding_model=MockEmbedding(embed_dim=1536))
    result = await adapter.build("project-a", "kgen_restart", (chunk,))
    await repo.add_generation(result, "project-a")
    await repo.publish_version("project-a", job.version_id, result.generation_id)
    fts = SQLiteFTS5IndexProvider(root / "retrieval.sqlite3", namespace="knowledge")
    audit = KnowledgeAuditWriter(MemoryAuditPort())
    search = HybridKnowledgeSearch(repo, fts, adapter, audit=audit)
    await search.initialize()
    await search.rebuild("project-a")

    restarted_repo = SQLiteKnowledgeRepository(root)
    await restarted_repo.initialize()
    restarted_adapter = LlamaIndexSemanticIndex(restarted_repo, root, settings, embedding_model=MockEmbedding(embed_dim=1536))
    restarted_fts = SQLiteFTS5IndexProvider(root / "retrieval.sqlite3", namespace="knowledge")
    restarted_search = HybridKnowledgeSearch(restarted_repo, restarted_fts, restarted_adapter, audit=audit)
    await restarted_search.initialize()
    hits, semantic_unavailable = await restarted_search.search(access, "如何执行回滚检查")

    assert semantic_unavailable is False
    assert hits and hits[0].citation_id == chunk.citation_id
    assert "semantic" in hits[0].match_reasons
