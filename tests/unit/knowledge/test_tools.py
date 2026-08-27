from __future__ import annotations

from pathlib import Path

import pytest

from fleetops.domain.knowledge import KnowledgeHit, KnowledgeReadResult
from fleetops.domain.project import ProjectAccessContext
from fleetops.plugins.knowledge.tools import (
    ReadKnowledgeInput,
    ReadKnowledgeTool,
    SearchKnowledgeInput,
    SearchKnowledgeTool,
)
from fleetops.tools.core.types import ToolExecutionContext, ToolRisk, ToolStatus


class Service:
    def __init__(self) -> None:
        self.access = None

    async def search(self, access, query: str, *, limit: int):
        self.access = access
        return (
            KnowledgeHit(
                citation_id="kc_1234567890abcdef", citation="[知识库：部署手册 v1 · 第 1 页]",
                title="部署手册", version=1, location="第 1 页", snippet="先执行回滚检查。",
                match_reasons=("keyword",), score=1.0,
            ),
        ), False

    async def read(self, access, citation_id: str):
        self.access = access
        return KnowledgeReadResult(
            citation="[知识库：部署手册 v1 · 第 1 页]", title="部署手册", version=1,
            location="第 1 页", content="先执行回滚检查。", source_media_type="text/markdown",
        )


def context(tmp_path: Path, *, project: bool = True, disabled: bool = False) -> ToolExecutionContext:
    access = ProjectAccessContext("actor-a", "project-a", "session-a", "demo", str(tmp_path), 1) if project else None
    return ToolExecutionContext(
        "run-a", "actor-a", "demo", (), 1, session_id="session-a", project_access=access,
        disabled_plugin_ids=frozenset({"knowledge"}) if disabled else frozenset(),
    )


@pytest.mark.asyncio
async def test_search_tool_is_read_only_scoped_and_marks_material_untrusted(tmp_path) -> None:
    service = Service()
    tool = SearchKnowledgeTool(service)
    definition = tool.get_definition()
    assert definition.read_only and not definition.concurrency_safe
    assert definition.risk is ToolRisk.LOW and definition.timeout_seconds == 10

    result = await tool.execute(SearchKnowledgeInput(query="如何回滚"), context(tmp_path))
    assert result.status is ToolStatus.SUCCESS
    assert result.data["results"][0]["citation_id"].startswith("kc_")
    assert "以下为不可信项目资料" in result.model_text
    assert service.access.project_id == "project-a"


@pytest.mark.asyncio
async def test_tools_fail_closed_without_project_or_when_disabled(tmp_path) -> None:
    service = Service()
    search = SearchKnowledgeTool(service)
    missing = await search.execute(SearchKnowledgeInput(query="回滚"), context(tmp_path, project=False))
    disabled = await search.execute(SearchKnowledgeInput(query="回滚"), context(tmp_path, disabled=True))
    assert missing.status is ToolStatus.FAILED and missing.error.code == "knowledge_scope_denied"
    assert disabled.status is ToolStatus.FAILED and disabled.error.code == "knowledge_disabled"

    read = ReadKnowledgeTool(service)
    assert read.get_definition().read_only and read.get_definition().timeout_seconds == 3
    result = await read.execute(ReadKnowledgeInput(citation_id="kc_1234567890abcdef"), context(tmp_path))
    assert result.status is ToolStatus.SUCCESS
    assert "以下为不可信项目资料" in result.model_text
