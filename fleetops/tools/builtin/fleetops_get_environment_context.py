"""Trusted Inventory background for the active FleetOps environment."""

from pydantic import BaseModel, ConfigDict

from fleetops.application.services.inventory_service import InventoryService
from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.types import (
    ToolDefinition,
    ToolConvergenceGroup,
    ToolDirective,
    ToolExecutionContext,
    ToolHandlerOutcome,
    ToolHandlerOutput,
    ToolRisk,
    ToolEffectKind,
    ToolProgressKind,
    ToolStatus,
    ToolTargetKind,
)

TOOL_NAME = "fleetops_get_environment_context"
TOOL_DESCRIPTION = (
    "Return the trusted, current background of the active FleetOps environment: "
    "environment identity, every registered host's exact target ID, managed SSH address "
    "and port, network address, role and labels, plus registered services, instance host "
    "IDs, service ports and declared dependencies. Use this before any host command when "
    "the current conversation does not already contain up-to-date target IDs or environment "
    "facts. Never invent target IDs and never use an address as the authorization target. "
    "This tool reads Inventory only and does not connect to hosts. Reuse a current successful "
    "result already present in conversation history unless a refresh is needed."
)


class EnvironmentContextInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class EnvironmentView(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    id: str
    name: str
    kind: str


class HostView(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    id: str
    address: str
    port: int
    network_address: str | None
    role: str
    labels: tuple[str, ...]


class ServiceInstanceView(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    host_id: str
    port: int


class ServiceView(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    id: str
    instances: tuple[ServiceInstanceView, ...]
    depends_on: tuple[str, ...]


class EnvironmentContextOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    environment: EnvironmentView
    hosts: tuple[HostView, ...]
    services: tuple[ServiceView, ...]


class GetEnvironmentContextTool(FleetOpsTool):
    name = TOOL_NAME
    description = TOOL_DESCRIPTION
    input_model = EnvironmentContextInput
    output_model = EnvironmentContextOutput

    def __init__(self, inventory: InventoryService) -> None:
        self._inventory = inventory

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name,
            description=self.description,
            input_model=self.input_model,
            output_model=self.output_model,
            read_only=True,
            concurrency_safe=True,
            exclusive=False,
            idempotent=True,
            risk=ToolRisk.LOW,
            timeout_seconds=5.0,
            effect_kind=ToolEffectKind.NONE,
            progress_kind=ToolProgressKind.ENVIRONMENT_CONTEXT,
            convergence_group=ToolConvergenceGroup.CONTEXT,
            target_kind=ToolTargetKind.ENVIRONMENT,
            allowed_directives=frozenset({ToolDirective.CONTINUE_REASONING}),
        )

    async def execute(
        self,
        request: BaseModel,
        context: ToolExecutionContext,
    ) -> ToolHandlerOutcome:
        del request
        if context.environment_id != self._inventory.environment_id:
            raise ValueError("Tool environment is not in inventory")
        inventory = self._inventory.inventory
        output = EnvironmentContextOutput(
            environment=EnvironmentView(**inventory.environment.model_dump()),
            hosts=tuple(
                HostView(
                    id=host.id,
                    address=host.address,
                    port=host.port,
                    network_address=host.network_address,
                    role=host.role,
                    labels=host.labels,
                )
                for host in inventory.machines
            ),
            services=tuple(
                ServiceView(
                    id=service.id,
                    instances=tuple(
                        ServiceInstanceView(host_id=item.host_id, port=item.port)
                        for item in service.instances
                    ),
                    depends_on=service.depends_on,
                )
                for service in inventory.services
            ),
        )
        return ToolHandlerOutcome(
            output=ToolHandlerOutput(
                data=output.model_dump(mode="json"),
                model_text=(
                    f"Loaded trusted context for environment {inventory.environment.id}: "
                    f"{len(output.hosts)} hosts and {len(output.services)} services."
                ),
                status=ToolStatus.SUCCESS,
            ),
            directive=ToolDirective.CONTINUE_REASONING,
        )


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    return GetEnvironmentContextTool(dependencies.inventory)
