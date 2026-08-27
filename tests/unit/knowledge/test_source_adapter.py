from __future__ import annotations

from types import SimpleNamespace

import pytest

from fleetops.infrastructure.attachments.models import AttachmentState
from fleetops.infrastructure.knowledge.source_adapter import (
    KnowledgeSourceError,
    ManagedKnowledgeSource,
    _extract_sections,
)


def test_markdown_sections_keep_nested_heading_paths() -> None:
    sections = _extract_sections(
        "# 发布\n总览。\n\n## 回滚\n先冻结变更。\n\n# 监控\n观察错误率。".encode(),
        "text/markdown",
    )

    assert sections == [
        ("发布", "发布", "总览。"),
        ("发布 / 回滚", "回滚", "先冻结变更。"),
        ("监控", "监控", "观察错误率。"),
    ]


def test_plain_text_keeps_paragraph_locations() -> None:
    sections = _extract_sections("第一段。\n\n第二段。".encode(), "text/plain")
    assert [item[0] for item in sections] == ["段落 1", "段落 2"]


def test_pdf_parser_dependency_failure_has_a_recoverable_error_code(monkeypatch) -> None:
    monkeypatch.setitem(__import__("sys").modules, "pypdf", None)

    with pytest.raises(KnowledgeSourceError) as error:
        _extract_sections(b"%PDF-1.7", "application/pdf")

    assert error.value.code == "knowledge_pdf_parser_unavailable"


@pytest.mark.asyncio
async def test_pdf_preflight_reports_a_missing_parser_before_creating_a_job(tmp_path, monkeypatch) -> None:
    class Attachments:
        async def get(self, attachment_id, *, actor_id):
            return SimpleNamespace(
                state=AttachmentState.STAGED,
                sniffed_media_type="application/pdf",
                byte_count=128,
                display_name="manual.pdf",
                blob_sha256="a" * 64,
            )

    source = ManagedKnowledgeSource(Attachments(), tmp_path / "knowledge")
    monkeypatch.setattr(
        "fleetops.infrastructure.knowledge.source_adapter._pdf_parser_available",
        lambda: False,
    )

    with pytest.raises(KnowledgeSourceError) as error:
        await source.preflight("attachment-a", "actor-a")

    assert error.value.code == "knowledge_pdf_parser_unavailable"
