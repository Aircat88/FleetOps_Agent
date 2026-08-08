"""Bounded workspace file listing."""

from pydantic import BaseModel, ConfigDict, Field

from fleetops.application.ports.workspace import WorkspacePort
from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.types import (
    ToolConvergenceGroup, ToolDefinition, ToolDirective, ToolEffectKind,
    ToolExecutionContext, ToolHandlerOutcome, ToolHandlerOutput, ToolProgressKind,
    ToolRisk, ToolStatus, ToolTargetKind,
)

TOOL_NAME = "list_files"


class ListFilesInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    pattern: str = Field(default="**/*", min_length=1, max_length=1024)
    limit: int = Field(default=500, ge=1, le=2000)


class ListFilesOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    entries: tuple[dict[str, object], ...]
    truncated: bool


class ListFilesTool(FleetOpsTool):
    name = TOOL_NAME
    description = "List workspace files using a bounded glob and stable path ordering."
    input_model = ListFilesInput
    output_model = ListFilesOutput

    def __init__(self, workspace: WorkspacePort) -> None:
        self._workspace = workspace

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name, description=self.description, input_model=self.input_model,
            output_model=self.output_model, read_only=True, concurrency_safe=True,
            exclusive=False, idempotent=True, risk=ToolRisk.LOW, timeout_seconds=10,
            effect_kind=ToolEffectKind.READ, progress_kind=ToolProgressKind.WORKSPACE,
            convergence_group=ToolConvergenceGroup.CONTEXT, target_kind=ToolTargetKind.NONE,
            operation_family="workspace.list", scope_description="workspace glob",
        )

    async def execute(self, request: BaseModel, context: ToolExecutionContext) -> ToolHandlerOutcome:
        del context
        assert isinstance(request, ListFilesInput)
        entries = await self._workspace.list(request.pattern, limit=request.limit + 1)
        truncated = len(entries) > request.limit
        entries = entries[: request.limit]
        data = tuple({"path": item.path, "is_directory": item.is_directory, "byte_count": item.byte_count} for item in entries)
        output = ListFilesOutput(entries=data, truncated=truncated)
        model_text = "\n".join(item.path + ("/" if item.is_directory else "") for item in entries)
        if truncated:
            model_text += "\n[results truncated; narrow the pattern]"
        return ToolHandlerOutcome(ToolHandlerOutput(data=output.model_dump(mode="json"), model_text=model_text, status=ToolStatus.SUCCESS), ToolDirective.CONTINUE_REASONING)


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    if dependencies.workspace is None:
        raise ValueError("workspace is not configured")
    return ListFilesTool(dependencies.workspace)

