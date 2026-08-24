"""A0 synthetic provider and consumer; no production capability dependency."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from fleetops.application.ports.synthetic import SYNTHETIC_ECHO_SERVICE, SyntheticEchoService
from fleetops.plugins.contracts import (
    ModelInstruction, PluginContribution, PluginDescriptor, PluginHealth,
    ServiceBinding, ServiceResolver,
)
from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.types import (
    ToolConvergenceGroup, ToolDefinition, ToolExecutionContext, ToolHandlerOutput,
    ToolRisk, ToolStatus, ToolTargetKind,
)


class SyntheticProvider:
    descriptor = PluginDescriptor(
        plugin_id="synthetic_provider", display_name="Synthetic Provider", owner="tests",
        contract_version=1, implementation_id="tests.synthetic-provider", implementation_version="1.0.0",
        provides=(SYNTHETIC_ECHO_SERVICE,),
    )

    def __init__(self, value_prefix: str = "") -> None:
        self.descriptor = type(self).descriptor
        self.contribution = PluginContribution(services=(ServiceBinding(
            SYNTHETIC_ECHO_SERVICE, _Echo(value_prefix)
        ),))
        self.initialized = False
        self.closed = False

    async def initialize(self) -> None:
        self.initialized = True

    async def health(self) -> PluginHealth:
        from datetime import datetime, timezone
        return PluginHealth(status="ready" if self.initialized else "starting", code="ok", safe_summary="Synthetic provider", checked_at=datetime.now(timezone.utc))

    async def close(self) -> None:
        self.closed = True


class _Echo:
    def __init__(self, prefix: str) -> None:
        self.prefix = prefix

    def echo(self, value: str) -> str:
        return self.prefix + value


class SyntheticProviderFactory:
    descriptor = SyntheticProvider.descriptor
    class config_model(BaseModel):
        model_config = ConfigDict(frozen=True, extra="forbid")

    def create(self, config: BaseModel, services: ServiceResolver, data_dir: Path) -> SyntheticProvider:
        del config, services, data_dir
        return SyntheticProvider()


class EchoInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    value: str = Field(min_length=1, max_length=1024)


class EchoOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    value: str = Field(min_length=1, max_length=1024)


class SyntheticEchoTool(FleetOpsTool):
    name = "synthetic_echo"
    description = "Echo a bounded value through the synthetic provider."
    input_model = EchoInput
    output_model = EchoOutput

    def __init__(self, service: SyntheticEchoService) -> None:
        self._service = service

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name, description=self.description, input_model=self.input_model,
            output_model=self.output_model, read_only=True, concurrency_safe=True,
            exclusive=False, idempotent=True, risk=ToolRisk.LOW, timeout_seconds=5,
            target_kind=ToolTargetKind.NONE, operation_family="synthetic.echo",
            scope_description="Echo a bounded test value", authority_owner="tests",
            convergence_group=ToolConvergenceGroup.DEFAULT,
        )

    async def execute(self, request: EchoInput, context: ToolExecutionContext) -> ToolHandlerOutput:
        value = self._service.echo(request.value)
        return ToolHandlerOutput(data={"value": value}, model_text=value, status=ToolStatus.SUCCESS)


class SyntheticConsumer:
    descriptor = PluginDescriptor(
        plugin_id="synthetic_consumer", display_name="Synthetic Consumer", owner="tests",
        contract_version=1, implementation_id="tests.synthetic-consumer", implementation_version="1.0.0",
        requires=(SYNTHETIC_ECHO_SERVICE,),
    )

    def __init__(self, service: SyntheticEchoService) -> None:
        self.descriptor = type(self).descriptor
        self.contribution = PluginContribution(
            tools=(SyntheticEchoTool(service),),
            instructions=(ModelInstruction("usage", "Use this Tool for bounded synthetic echo checks.", ("synthetic_echo",)),),
        )

    async def initialize(self) -> None: pass
    async def close(self) -> None: pass
    async def health(self) -> PluginHealth:
        from datetime import datetime, timezone
        return PluginHealth(status="ready", code="ok", safe_summary="Synthetic consumer", checked_at=datetime.now(timezone.utc))


class SyntheticConsumerFactory:
    descriptor = SyntheticConsumer.descriptor
    class config_model(BaseModel):
        model_config = ConfigDict(frozen=True, extra="forbid")

    def create(self, config: BaseModel, services: ServiceResolver, data_dir: Path) -> SyntheticConsumer:
        del config, data_dir
        return SyntheticConsumer(services.require(SYNTHETIC_ECHO_SERVICE))
