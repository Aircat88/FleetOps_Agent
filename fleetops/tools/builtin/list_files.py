"""Bounded workspace file listing."""

from pydantic import BaseModel, ConfigDict, Field

from fleetops.application.ports.workspace import WorkspacePort
from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.types import (
    ToolConvergenceGroup, ToolDefinition, ToolEffectKind,
    ToolExecutionContext, ToolHandlerOutput, ToolProgressKind,
    ToolRisk, ToolStatus, ToolTargetKind,
)
from fleetops.tools.core.workspace_location import (
    LocalWorkspaceLocation, WorkspaceLocation, resolve_workspace,
)

TOOL_NAME = "list_files"


class ListFilesInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    pattern: str = Field(default="**/*", min_length=1, max_length=1024)
    location: WorkspaceLocation = Field(default_factory=LocalWorkspaceLocation)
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

    def __init__(self, workspace: WorkspacePort, remote_workspaces=None) -> None:
        self._workspace = workspace
        self._remote_workspaces = remote_workspaces

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name, description=self.description, input_model=self.input_model,
            output_model=self.output_model, read_only=True, concurrency_safe=True,
            exclusive=False, idempotent=True, risk=ToolRisk.LOW, timeout_seconds=10,
            effect_kind=ToolEffectKind.READ, progress_kind=ToolProgressKind.WORKSPACE,
            convergence_group=ToolConvergenceGroup.CONTEXT, target_kind=ToolTargetKind.LOCATION,
            operation_family="workspace.list", scope_description="workspace glob",
            authority_owner="workspace_port",
        )

    async def execute(self, request: BaseModel, context: ToolExecutionContext) -> ToolHandlerOutput:
        assert isinstance(request, ListFilesInput)
        workspace = await resolve_workspace(
            request.location, context, self._workspace, self._remote_workspaces,
        )
        entries = await workspace.list(request.pattern, limit=request.limit + 1)
        truncated = len(entries) > request.limit
        entries = entries[: request.limit]
        data = tuple({"path": item.path, "is_directory": item.is_directory, "byte_count": item.byte_count} for item in entries)
        output = ListFilesOutput(entries=data, truncated=truncated)
        model_text = "\n".join(item.path + ("/" if item.is_directory else "") for item in entries)
        if truncated:
            model_text += "\n[results truncated; narrow the pattern]"
        return ToolHandlerOutput(data=output.model_dump(mode="json"), model_text=model_text, status=ToolStatus.SUCCESS)


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    if dependencies.workspace is None:
        raise ValueError("workspace is not configured")
    return ListFilesTool(dependencies.workspace, dependencies.remote_workspaces)
