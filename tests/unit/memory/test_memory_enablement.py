from __future__ import annotations

from pathlib import Path

import pytest

from fleetops.application.ports.memory import MemoryProjectSettings
from fleetops.application.services.memory_service import MemoryService, MemoryServiceError
from fleetops.domain.project import ProjectAccessContext
from fleetops.infrastructure.memory.storage import MemoryStorage


def _access(tmp_path: Path, project_id: str = "project-a") -> ProjectAccessContext:
    return ProjectAccessContext(
        "actor-a", project_id, f"session-{project_id}", "env",
        str(tmp_path.resolve()), 1,
    )


@pytest.mark.asyncio
async def test_project_memory_enablement_is_optimistic_and_scope_isolated(tmp_path: Path) -> None:
    storage = MemoryStorage(tmp_path / "memory")
    await storage.initialize()
    service = MemoryService(storage.repository)
    first = _access(tmp_path)

    assert await service.project_settings(first) == MemoryProjectSettings(
        enabled=True, revision=0,
    )
    disabled = await service.set_project_enabled(
        first, enabled=False, expected_revision=0,
    )
    assert disabled.enabled is False
    assert disabled.revision == 1
    assert (await service.project_settings(_access(tmp_path, "project-b"))).enabled is True
    with pytest.raises(MemoryServiceError, match="disabled") as exc:
        await service.search(first, "anything")
    assert exc.value.code == "memory_disabled"
    with pytest.raises(MemoryServiceError) as stale:
        await service.set_project_enabled(first, enabled=True, expected_revision=0)
    assert stale.value.code == "memory_revision_conflict"
    assert (await service.set_project_enabled(
        first, enabled=True, expected_revision=1,
    )).enabled is True
