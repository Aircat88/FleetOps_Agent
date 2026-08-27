from __future__ import annotations

from types import SimpleNamespace

from fleetops.domain.knowledge import ExtractedKnowledgeSource, KnowledgeSourceSnapshot
from fleetops.infrastructure.knowledge.index_worker import KnowledgeIndexWorker


def test_chunking_keeps_section_locations_titles_and_stable_ids() -> None:
    worker = KnowledgeIndexWorker(
        None, None, None, None, None, chunk_size_tokens=512, chunk_overlap_tokens=64, max_active_chunks=10_000,
    )
    job = SimpleNamespace(project_id="project-a", document_id="kdoc_a", version_id="kver_a")
    extracted = ExtractedKnowledgeSource(
        KnowledgeSourceSnapshot("a" * 64, "sources/a.bin", "text/markdown", 32, "manual.md", __import__("datetime").datetime.now(__import__("datetime").timezone.utc)),
        "markdown", "1", (("发布", "发布", "蓝绿发布。"), ("发布 / 回滚", "回滚", "先冻结变更。")), "b" * 64,
    )

    first = worker._chunks(job, extracted, "发布手册", 2)
    second = worker._chunks(job, extracted, "发布手册", 2)

    assert [item.location_label for item in first] == ["发布", "发布 / 回滚"]
    assert {item.title for item in first} == {"发布手册"}
    assert {item.version_no for item in first} == {2}
    assert [item.chunk_id for item in first] == [item.chunk_id for item in second]
