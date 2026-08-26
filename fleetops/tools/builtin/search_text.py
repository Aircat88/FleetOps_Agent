"""Structured regex search inside a workspace."""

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

TOOL_NAME = "search_text"


class SearchTextInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    pattern: str = Field(min_length=1, max_length=1000)
    location: WorkspaceLocation = Field(default_factory=LocalWorkspaceLocation)
    path_pattern: str = Field(default="**/*", min_length=1, max_length=1024)
    limit: int = Field(default=200, ge=1, le=1000)


class SearchTextOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    matches: tuple[dict[str, object], ...]
    truncated: bool


class SearchTextTool(FleetOpsTool):
    name = TOOL_NAME
    description = "Search text files in the workspace and return bounded path, line, column, and preview matches."
    input_model = SearchTextInput
    output_model = SearchTextOutput

    def __init__(self, workspace: WorkspacePort, remote_workspaces=None) -> None:
        self._workspace = workspace
        self._remote_workspaces = remote_workspaces

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name, description=self.description, input_model=self.input_model,
            output_model=self.output_model, read_only=True, concurrency_safe=True,
            exclusive=False, idempotent=True, risk=ToolRisk.LOW, timeout_seconds=15,
            effect_kind=ToolEffectKind.READ, progress_kind=ToolProgressKind.WORKSPACE,
            convergence_group=ToolConvergenceGroup.CONTEXT, target_kind=ToolTargetKind.LOCATION,
            operation_family="workspace.search", scope_description="workspace path pattern",
            authority_owner="workspace_port",
        )

    async def execute(self, request: BaseModel, context: ToolExecutionContext) -> ToolHandlerOutput:
        assert isinstance(request, SearchTextInput)
        workspace = await resolve_workspace(
            request.location, context, self._workspace, self._remote_workspaces,
        )
        matches = await workspace.search(request.pattern, path_pattern=request.path_pattern, limit=request.limit + 1)
        truncated = len(matches) > request.limit
        matches = matches[: request.limit]
        data = tuple({"path": item.path, "line": item.line, "column": item.column, "preview": item.preview} for item in matches)
        output = SearchTextOutput(matches=data, truncated=truncated)
        model_text = "\n".join(f"{item.path}:{item.line}:{item.column}: {item.preview}" for item in matches)
        if truncated:
            model_text += "\n[results truncated; narrow the query]"
        return ToolHandlerOutput(data=output.model_dump(mode="json"), model_text=model_text or "No matches.", status=ToolStatus.SUCCESS)


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    if dependencies.workspace is None:
        raise ValueError("workspace is not configured")
    return SearchTextTool(dependencies.workspace, dependencies.remote_workspaces)
