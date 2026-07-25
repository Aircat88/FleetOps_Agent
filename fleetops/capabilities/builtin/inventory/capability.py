"""Static registration of model-selectable Inventory queries."""

from fleetops.agent_runtime.tools.types import (
    ToolDefinition,
    ToolRegistration,
    ToolRisk,
    ToolTargetKind,
)
from fleetops.application.services.inventory_service import InventoryService
from fleetops.capabilities.builtin.inventory.handlers import InventoryHandlers
from fleetops.capabilities.builtin.inventory.schemas import (
    GetServiceTopologyInput,
    ListHostsInput,
    ListHostsOutput,
    ListServicesInput,
    ListServicesOutput,
    ServiceTopologyOutput,
)


def inventory_registrations(
    inventory: InventoryService,
) -> tuple[ToolRegistration, ...]:
    handlers = InventoryHandlers(inventory)
    definitions = (
        _definition(
            "inventory_list_hosts",
            "List hosts registered in the current environment, including stable host IDs, managed SSH address/port, network address, roles, and labels. Use returned host IDs as targets for host-level tools; never substitute an address as the authorization target. This does not connect to servers.",
            ListHostsInput,
            ListHostsOutput,
        ),
        _definition(
            "inventory_list_services",
            "List services registered in the current environment and the host IDs where each service is expected to run.",
            ListServicesInput,
            ListServicesOutput,
        ),
        _definition(
            "inventory_get_service_topology",
            "Resolve one registered service to its host IDs and declared service dependencies before calling host-level tools.",
            GetServiceTopologyInput,
            ServiceTopologyOutput,
        ),
    )
    handler_values = (
        handlers.list_hosts,
        handlers.list_services,
        handlers.get_service_topology,
    )
    return tuple(
        ToolRegistration(definition, handler)
        for definition, handler in zip(definitions, handler_values, strict=True)
    )


def _definition(name, description, input_model, output_model) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        description=description,
        input_model=input_model,
        output_model=output_model,
        read_only=True,
        concurrency_safe=True,
        exclusive=False,
        idempotent=True,
        risk=ToolRisk.LOW,
        timeout_seconds=5.0,
        target_kind=ToolTargetKind.ENVIRONMENT,
        max_attempts=1,
    )
