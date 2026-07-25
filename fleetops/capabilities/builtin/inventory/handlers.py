"""Deterministic Inventory handlers without model or transport access."""

from __future__ import annotations

from fleetops.agent_runtime.tools.invoker import ToolExecutionContext, ToolHandlerOutput
from fleetops.application.services.inventory_service import InventoryService
from fleetops.capabilities.builtin.inventory.schemas import (
    GetServiceTopologyInput,
    InventoryHost,
    InventoryService as InventoryServiceView,
    ListHostsInput,
    ListHostsOutput,
    ListServicesInput,
    ListServicesOutput,
    ServiceTopologyOutput,
)


class InventoryHandlers:
    def __init__(self, inventory: InventoryService) -> None:
        self._inventory = inventory

    async def list_hosts(
        self, request: ListHostsInput, execution: ToolExecutionContext
    ) -> ToolHandlerOutput:
        del request, execution
        output = ListHostsOutput(
            environment_id=self._inventory.environment_id,
            environment_name=self._inventory.inventory.environment.name,
            environment_kind=self._inventory.inventory.environment.kind,
            hosts=tuple(
                InventoryHost(
                    id=host.id,
                    address=host.address,
                    port=host.port,
                    network_address=host.network_address,
                    role=host.role,
                    labels=host.labels,
                )
                for host in self._inventory.inventory.hosts
            ),
        )
        return ToolHandlerOutput(
            data=output.model_dump(mode="json"),
            model_text=f"Found {len(output.hosts)} registered host(s).",
        )

    async def list_services(
        self, request: ListServicesInput, execution: ToolExecutionContext
    ) -> ToolHandlerOutput:
        del request, execution
        services = tuple(
            self._service_view(service.id)
            for service in self._inventory.inventory.services
        )
        output = ListServicesOutput(
            environment_id=self._inventory.environment_id,
            services=services,
        )
        return ToolHandlerOutput(
            data=output.model_dump(mode="json"),
            model_text=f"Found {len(services)} registered service(s).",
        )

    async def get_service_topology(
        self, request: GetServiceTopologyInput, execution: ToolExecutionContext
    ) -> ToolHandlerOutput:
        del execution
        output = ServiceTopologyOutput(
            environment_id=self._inventory.environment_id,
            service=self._service_view(request.service_id),
            dependency_host_ids=self._inventory.dependency_host_ids(
                request.service_id
            ),
        )
        return ToolHandlerOutput(
            data=output.model_dump(mode="json"),
            model_text=f"Resolved topology for service {request.service_id}.",
        )

    def _service_view(self, service_id: str) -> InventoryServiceView:
        service = self._inventory.service(service_id)
        return InventoryServiceView(
            id=service.id,
            host_ids=tuple(instance.host_id for instance in service.instances),
            depends_on=service.depends_on,
        )
