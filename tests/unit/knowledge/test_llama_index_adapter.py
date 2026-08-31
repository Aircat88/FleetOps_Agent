from __future__ import annotations

from datetime import datetime, timezone

import pytest
from llama_index.core.embeddings import MockEmbedding
from pydantic import PrivateAttr

from fleetops.config.application import KnowledgeEmbeddingSettings
from fleetops.domain.knowledge import KnowledgeChunk
from fleetops.infrastructure.knowledge.llama_index_adapter import LlamaIndexSemanticIndex
from fleetops.infrastructure.knowledge.sqlite_repository import KnowledgeRepositoryError, SQLiteKnowledgeRepository


class CountingEmbedding(MockEmbedding):
    _batch_calls: int = PrivateAttr(default=0)

    def __init__(self, dimension: int = 1536) -> None:
        super().__init__(dimension)
        self._batch_calls = 0

    @property
    def batch_calls(self) -> int:
        return self._batch_calls

    async def aget_text_embedding_batch(self, texts, **kwargs):
        self._batch_calls += 1
        return await super().aget_text_embedding_batch(texts, **kwargs)


def chunk() -> KnowledgeChunk:
    return KnowledgeChunk(
        chunk_id="kch_test", citation_id="kc_test_citation_123456", project_id="project-a",
        document_id="kdoc_test", version_id="kver_test", version_no=1, section_id="ksec_test",
        ordinal=0, title="部署手册", location_label="段落 1", text="蓝绿发布需要回滚检查。",
        text_sha256="c" * 64, token_count=5,
    )


@pytest.mark.asyncio
async def test_adapter_persists_reload_and_reuses_embedding_cache(tmp_path) -> None:
    repo = SQLiteKnowledgeRepository(tmp_path / "knowledge")
    await repo.initialize()
    settings = KnowledgeEmbeddingSettings(_env_file=None)
    first_embedding = CountingEmbedding()
    first = LlamaIndexSemanticIndex(repo, tmp_path / "knowledge", settings, embedding_model=first_embedding)
    result = await first.build("project-a", "kgen_first", (chunk(),))
    assert result.dimension == 1536
    assert first_embedding.batch_calls == 1
    await first.evict("project-a", "kgen_first")
    hits = await first.query("project-a", "kgen_first", "回滚检查", 5)
    assert hits[0].chunk_id == "kch_test"
    cached_embedding = CountingEmbedding()
    second = LlamaIndexSemanticIndex(repo, tmp_path / "knowledge", settings, embedding_model=cached_embedding)
    await second.build("project-a", "kgen_second", (chunk(),))
    assert cached_embedding.batch_calls == 0


@pytest.mark.asyncio
async def test_adapter_rejects_non_1536_vectors(tmp_path) -> None:
    repo = SQLiteKnowledgeRepository(tmp_path / "knowledge")
    await repo.initialize()
    adapter = LlamaIndexSemanticIndex(repo, tmp_path / "knowledge", KnowledgeEmbeddingSettings(_env_file=None), embedding_model=CountingEmbedding(8))
    with pytest.raises(KnowledgeRepositoryError, match="unsupported vector dimension"):
        await adapter.build("project-a", "kgen_bad", (chunk(),))


@pytest.mark.asyncio
async def test_adapter_uses_the_profile_embedding_dimension(tmp_path) -> None:
    repo = SQLiteKnowledgeRepository(tmp_path / "knowledge")
    await repo.initialize()
    settings = KnowledgeEmbeddingSettings(_env_file=None)
    adapter = LlamaIndexSemanticIndex(
        repo,
        tmp_path / "knowledge",
        settings,
        embedding_dimension=8,
        embedding_model=CountingEmbedding(8),
    )
    result = await adapter.build("project-a", "kgen_dimension_8", (chunk(),))
    assert result.dimension == 8
    assert adapter.profile_id(settings, embedding_dimension=8) != adapter.profile_id(settings)
