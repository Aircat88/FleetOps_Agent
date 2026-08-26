from pathlib import Path

import pytest

from fleetops.application.services.inventory_service import InventoryService
from fleetops.infrastructure.inventory.yaml_repository import YamlInventoryRepository
from fleetops.tools.builtin.fleetops_get_environment_context import (
    EnvironmentContextInput,
    GetEnvironmentContextTool,
)
from fleetops.tools.builtin.fleetops_request_user_input import (
    RequestUserInputInput,
    RequestUserInputTool,
)
from fleetops.tools.core.types import (
    ToolExecutionContext,
    ToolPrepareContext,
    ToolTargetKind,
)


def inventory() -> InventoryService:
    return InventoryService(
        YamlInventoryRepository(Path("infra/demo/inventory/demo.yaml")).load()
    )


def execution(target_ids=()):
    return ToolExecutionContext("run", "actor", "demo", tuple(target_ids), 1)


@pytest.mark.asyncio
async def test_request_user_input_prepare_returns_typed_interaction_intent():
    tool = RequestUserInputTool()
    outcome = await tool.prepare(
        RequestUserInputInput(question="Which host?", missing_fields=("host",)),
        ToolPrepareContext(
            actor_id="actor", session_id="session", root_user_message_id="root",
            source_run_id="run", source_call_id="call", environment_id="demo",
            workspace_root=None,
        ),
    )
    assert tool.get_definition().target_kind is ToolTargetKind.NONE
    assert outcome.kind == "user_input"
    assert outcome.prompt == "Which host?"


@pytest.mark.asyncio
async def test_environment_context_combines_inventory_without_ssh_secrets():
    source = inventory()
    outcome = await GetEnvironmentContextTool(source).execute(
        EnvironmentContextInput(), execution()
    )
    data = outcome.data
    assert data["environment"]["id"] == "demo"
    assert len(data["hosts"]) == len(source.inventory.machines)
    assert len(data["services"]) == len(source.inventory.services)
    serialized = str(data).lower()
    assert "username" not in serialized
    assert "identity_file" not in serialized
    assert "known_hosts_file" not in serialized
