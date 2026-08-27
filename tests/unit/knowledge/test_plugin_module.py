from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from fleetops.config.application import KnowledgeEmbeddingSettings
from fleetops.domain.knowledge import KnowledgeSourceSnapshot
from fleetops.plugins.knowledge.module import KnowledgePluginConfig, KnowledgePluginModule
from fleetops.testing.fake_ports import MemoryAuditPort


class Source:
    async def preflight(self, attachment_id, actor_id): raise AssertionError("not used")
    async def persist(self, attachment_id, actor_id): raise AssertionError("not used")
    async def extract(self, snapshot): raise AssertionError("not used")
    async def purge(self, snapshot): return None
    async def collect_unreferenced(self, referenced_storage_keys): return None


@pytest.mark.asyncio
async def test_knowledge_plugin_contributes_only_read_tools_and_closes_worker(tmp_path) -> None:
    module = KnowledgePluginModule(
        KnowledgePluginConfig(), tmp_path / "plugins" / "knowledge", source=Source(),
        embedding_settings=KnowledgeEmbeddingSettings(_env_file=None), audit=MemoryAuditPort(),
    )
    assert module.descriptor.requires
    assert {tool.name for tool in module.contribution.tools} == {"search_knowledge", "read_knowledge"}
    assert module.contribution.instructions[0].tool_names == ("search_knowledge", "read_knowledge")
    await module.initialize()
    health = await module.health()
    assert health.status == "degraded"
    await module.close()


@pytest.mark.asyncio
async def test_audit_outage_is_exposed_as_plugin_degraded_health(tmp_path) -> None:
    module = KnowledgePluginModule(
        KnowledgePluginConfig(), tmp_path / "plugins" / "knowledge", source=Source(),
        embedding_settings=KnowledgeEmbeddingSettings(_env_file=None),
        audit=MemoryAuditPort(fail_on_event="knowledge_search_completed"),
    )
    await module.initialize()
    try:
        await module.service.search(SimpleNamespace(project_id="project-a"), "部署规则")
        health = await module.health()
    finally:
        await module.close()
    assert health.status == "degraded"
    assert health.code == "knowledge_audit_unavailable"
