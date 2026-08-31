from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from fleetops.domain.knowledge import ExtractedKnowledgeSource, KnowledgeSourceSnapshot, SemanticBuildResult
from fleetops.infrastructure.knowledge.audit import KnowledgeAuditWriter
from fleetops.infrastructure.knowledge.index_worker import KnowledgeIndexWorker
from fleetops.infrastructure.knowledge.sqlite_repository import SQLiteKnowledgeRepository
from fleetops.testing.fake_ports import MemoryAuditPort


class Source:
    def __init__(self) -> None:
        self._texts = iter(("旧版本只允许蓝绿发布。", "新版本只允许金丝雀发布。"))

    async def extract(self, snapshot):
        return ExtractedKnowledgeSource(
            snapshot, "utf8-text", "1", (("段落 1", "", next(self._texts)),), "b" * 64,
        )


class Semantic:
    async def build(self, project_id, generation_id, chunks):
        return SemanticBuildResult(generation_id, f"vector/{project_id}/{generation_id}", len(chunks), 1536)

    async def build_for_profile(self, profile_id, project_id, generation_id, chunks):
        return SemanticBuildResult(
            generation_id, f"vector/{project_id}/{generation_id}", len(chunks), 1536,
            embedding_profile_id=profile_id,
        )

    async def invalidate_project(self, project_id):
        return None


class FailingStagedFts:
    def __init__(self) -> None:
        self.snapshots = []
        self.fail = False

    async def rebuild_for_chunks(self, chunks) -> None:
        self.snapshots.append(chunks)
        if self.fail:
            raise OSError("FTS rebuild failed")

    async def rebuild(self, project_id) -> None:
        raise AssertionError("a failed staged FTS must not publish and rebuild afterward")


@pytest.mark.asyncio
async def test_failed_staged_fts_keeps_the_previous_version_active(tmp_path) -> None:
    repo = SQLiteKnowledgeRepository(tmp_path / "knowledge")
    await repo.initialize()
    snapshot = KnowledgeSourceSnapshot(
        "a" * 64, "sources/a.bin", "text/plain", 24, "release.txt", datetime.now(timezone.utc),
    )
    original = await repo.create_import(
        SimpleNamespace(project_id="project-a"), source=snapshot, title="发布手册",
        replace_document_id=None, idempotency_key="original", chunk_profile_id="kcp_512_64",
        embedding_profile_id="kep_test",
    )
    fts = FailingStagedFts()
    worker = KnowledgeIndexWorker(
        repo, Source(), Semantic(), fts, KnowledgeAuditWriter(MemoryAuditPort()),
        chunk_size_tokens=512, chunk_overlap_tokens=64, max_active_chunks=10_000,
    )
    await worker._process(original)

    replacement = await repo.create_import(
        SimpleNamespace(project_id="project-a"), source=snapshot, title="发布手册",
        replace_document_id=original.document_id, idempotency_key="replacement", chunk_profile_id="kcp_512_64",
        embedding_profile_id="kep_test",
    )
    fts.fail = True
    await worker._process(replacement)

    detail = await repo.document_detail("project-a", original.document_id)
    assert detail is not None
    assert detail[0].active_version_id == original.version_id
    assert (await repo.job("project-a", replacement.job_id)).status.value == "retry"
    staged_version_ids = {chunk.version_id for chunk in fts.snapshots[-1]}
    assert staged_version_ids == {original.version_id, replacement.version_id}
