from pathlib import Path

import pytest

from fleetops.agent_runtime.run_context import RunSpec
from fleetops.agent_runtime.tools.types import ToolCallIntent, ToolStatus, ToolTargetKind
from fleetops.application.services.inventory_service import (
    InventoryService,
    InventoryTargetResolver,
)
from fleetops.application.services.read_only_policy import ReadOnlyFleetOpsPolicy
from fleetops.bootstrap.runtime import build_runtime, new_run_context
from fleetops.capabilities.builtin.inventory import inventory_registrations
from fleetops.config.runtime import RuntimeSettings
from fleetops.infrastructure.inventory.yaml_repository import YamlInventoryRepository
from fleetops.security.redaction import SecretRedactor
from fleetops.testing.fake_event_sink import MemoryEventSink
from fleetops.testing.fake_llm import FakeLLM
from fleetops.testing.fake_ports import MemoryAuditPort, MemoryEvidencePort


def inventory_service() -> InventoryService:
    return InventoryService(
        YamlInventoryRepository(Path("infra/demo/inventory/demo.yaml")).load()
    )


@pytest.mark.asyncio
async def test_inventory_query_runs_through_gateway_with_environment_target():
    inventory = inventory_service()
    registrations = inventory_registrations(inventory)
    bundle = build_runtime(
        FakeLLM([], model_id="fake-model"),
        RuntimeSettings(),
        registrations,
        ReadOnlyFleetOpsPolicy("demo"),
        InventoryTargetResolver(inventory),
        MemoryAuditPort(),
        MemoryEvidencePort(),
        SecretRedactor(),
    )
    spec = RunSpec(
        agent_id="test-agent",
        agent_version="v1",
        workflow_id="test-workflow",
        workflow_version="v1",
        environment_id="demo",
        model_id="fake-model",
        tool_names=bundle.toolset.names,
        prompt_version="p1",
        policy_version=bundle.policy_version,
    )
    context = new_run_context(bundle, "actor", spec, MemoryEventSink())

    result = await bundle.runtime.tools.invoke(
        ToolCallIntent(
            call_id="inventory-1",
            tool_name="inventory_list_hosts",
            arguments_json="{}",
        ),
        context,
    )

    assert result.status is ToolStatus.SUCCESS
    assert result.data["environment_name"] == "FleetOps local Docker demo"
    assert result.data["environment_kind"] == "test"
    assert [item["id"] for item in result.data["hosts"]] == [
        "gateway-01",
        "app-01",
        "app-02",
        "data-01",
    ]
    assert result.data["hosts"][0]["address"] == "127.0.0.1"
    assert result.data["hosts"][0]["port"] == 2221
    assert result.data["hosts"][0]["network_address"] == "gateway-01"
    definition = bundle.catalog.get_definition("inventory_list_hosts")
    assert definition is not None
    assert definition.target_kind is ToolTargetKind.ENVIRONMENT


@pytest.mark.asyncio
async def test_inventory_topology_returns_stable_service_targets():
    inventory = inventory_service()
    registration = next(
        item
        for item in inventory_registrations(inventory)
        if item.definition.name == "inventory_get_service_topology"
    )
    request = registration.definition.input_model(
        service_id="order-service"
    )
    output = await registration.handler(request, None)

    assert output.data["service"]["host_ids"] == ["app-01", "app-02"]
    assert output.data["service"]["depends_on"] == ["redis"]
