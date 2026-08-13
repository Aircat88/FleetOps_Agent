"""Copy this file to fleetops/tools/builtin/<tool_name>.py."""

from pydantic import BaseModel, ConfigDict

from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.types import (
    ToolDefinition, ToolExecutionContext, ToolHandlerOutput, ToolRisk,
    ToolTargetKind,
)

TOOL_NAME = "example_tool"
TOOL_DESCRIPTION = "Explain what this Tool returns, when to use it, and its safety limits."


class ExampleInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ExampleOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ExampleTool(FleetOpsTool):
    name = TOOL_NAME
    description = TOOL_DESCRIPTION
    input_model = ExampleInput
    output_model = ExampleOutput

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name, description=self.description,
            input_model=self.input_model, output_model=self.output_model,
            read_only=True, concurrency_safe=True, exclusive=False,
            idempotent=True, risk=ToolRisk.LOW, timeout_seconds=5.0,
            target_kind=ToolTargetKind.NONE,
            operation_family="replace.protocol_operation",
            scope_description="replace with the stable governed scope",
            authority_owner="replace_authority_owner",
        )

    async def execute(
        self, request: BaseModel, context: ToolExecutionContext
    ) -> ToolHandlerOutput:
        raise NotImplementedError


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    return ExampleTool()


# Checklist: exact filename/name; full description; frozen/forbid schemas; declared
# risk/read-only/idempotency/concurrency/timeout/target/effect mode/operation
# family/authority owner; no concrete Tool
# imports; no state mutation, provider client, SSH bypass, registry, or routing logic.
