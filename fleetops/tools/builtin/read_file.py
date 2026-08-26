"""Bounded workspace file reading."""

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

TOOL_NAME = "read_file"


class ReadFileInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    path: str = Field(min_length=1, max_length=4096)
    location: WorkspaceLocation = Field(default_factory=LocalWorkspaceLocation)
    offset: int = Field(default=0, ge=0)
    line_limit: int = Field(default=500, ge=1, le=2000)
    byte_limit: int = Field(default=64_000, ge=256, le=256_000)


class ReadFileOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    path: str
    text: str
    content_hash: str
    encoding: str
    newline: str
    total_lines: int
    next_offset: int | None
    truncated: bool


class ReadFileTool(FleetOpsTool):
    name = TOOL_NAME
    description = "Read a workspace file with stable line offsets and byte and line limits."
    input_model = ReadFileInput
    output_model = ReadFileOutput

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
            operation_family="workspace.read", scope_description="workspace-relative file",
            authority_owner="workspace_port",
        )

    async def execute(self, request: BaseModel, context: ToolExecutionContext) -> ToolHandlerOutput:
        assert isinstance(request, ReadFileInput)
        workspace = await resolve_workspace(
            request.location, context, self._workspace, self._remote_workspaces,
        )
        value = await workspace.read(request.path, offset=request.offset, line_limit=request.line_limit, byte_limit=request.byte_limit)
        output = ReadFileOutput(
            path=value.path, text=value.text, content_hash=value.content_hash,
            encoding=value.encoding, newline=value.newline, total_lines=value.total_lines,
            next_offset=value.next_offset, truncated=value.truncated,
        )
        return ToolHandlerOutput(
            data=output.model_dump(mode="json"), model_text=value.text,
            raw_output=value.text, status=ToolStatus.SUCCESS,
        )


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    if dependencies.workspace is None:
        raise ValueError("workspace is not configured")
    return ReadFileTool(dependencies.workspace, dependencies.remote_workspaces)
