from __future__ import annotations

from pathlib import Path

import pytest

from fleetops.domain.project import ProjectAccessContext
from fleetops.plugins.memory.module import MemoryPluginConfig, MemoryPluginModule


@pytest.mark.asyncio
async def test_memory_plugin_owns_application_data_and_closes_scheduler(tmp_path: Path) -> None:
    module = MemoryPluginModule(MemoryPluginConfig(), tmp_path / "plugins" / "memory")
    await module.initialize()
    access = ProjectAccessContext("actor", "project", "session", "env", str(tmp_path.resolve()), 1)
    assert module.storage.path == (tmp_path / "plugins" / "memory" / "memory.sqlite").resolve()
    assert module.contribution.context_contributors[0].contributor_id == "memory_hint"
    assert module.contribution.event_subscribers[0].event_types == (
        "agent_turn_completed", "context_compacted", "memory_candidate_proposed",
    )
    await module.close()
