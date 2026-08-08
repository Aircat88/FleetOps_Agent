"""Create a UTF-8 workspace file."""

from pydantic import BaseModel, ConfigDict, Field

from fleetops.application.ports.workspace import WorkspacePort
from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.types import (
    ToolConvergenceGroup, ToolDefinition, ToolDirective, ToolEffectKind,
    ToolExecutionContext, ToolHandlerOutcome, ToolHandlerOutput, ToolProgressKind,
    ToolRisk, ToolStatus, ToolTargetKind,
)

TOOL_NAME = "create_file"


class CreateFileInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    path: str = Field(min_length=1, max_length=4096)
    content: str = Field(max_length=2_000_000)
    overwrite: bool = False


class FileChangeOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    path: str
    operation: str
    before_hash: str | None
    after_hash: str | None
    diff: str


class CreateFileTool(FleetOpsTool):
    name = TOOL_NAME
    description = "Create one UTF-8 file inside the workspace; existing files conflict unless overwrite was approved."
    input_model = CreateFileInput
    output_model = FileChangeOutput

    def __init__(self, workspace: WorkspacePort) -> None:
        self._workspace = workspace

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name, description=self.description, input_model=self.input_model,
            output_model=self.output_model, read_only=False, concurrency_safe=False,
            exclusive=True, idempotent=False, risk=ToolRisk.MEDIUM, timeout_seconds=15,
            effect_kind=ToolEffectKind.WRITE, progress_kind=ToolProgressKind.WORKSPACE,
            convergence_group=ToolConvergenceGroup.LOCAL_EXECUTION, target_kind=ToolTargetKind.NONE,
            operation_family="workspace.create", scope_description="workspace-relative file",
        )

    async def execute(self, request: BaseModel, context: ToolExecutionContext) -> ToolHandlerOutcome:
        del context
        assert isinstance(request, CreateFileInput)
        change = await self._workspace.create(request.path, request.content, overwrite=request.overwrite)
        output = FileChangeOutput(
            path=change.path, operation=change.operation, before_hash=change.before_hash,
            after_hash=change.after_hash, diff=change.diff,
        )
        return ToolHandlerOutcome(ToolHandlerOutput(data=output.model_dump(mode="json"), model_text=change.diff, raw_output=change.diff, status=ToolStatus.SUCCESS), ToolDirective.CONTINUE_REASONING)


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    if dependencies.workspace is None:
        raise ValueError("workspace is not configured")
    return CreateFileTool(dependencies.workspace)
