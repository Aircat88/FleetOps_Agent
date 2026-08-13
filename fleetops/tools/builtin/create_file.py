"""Create a UTF-8 workspace file."""

from pydantic import BaseModel, ConfigDict, Field

from fleetops.application.ports.workspace import WorkspacePort
from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.types import (
    ToolConvergenceGroup, ToolDefinition, ToolEffectKind,
    ToolExecutionContext, ToolHandlerOutput, ToolPrepareContext, ToolProgressKind,
    ToolRisk, ToolStatus, ToolTargetKind, ToolVerification,
)
from fleetops.application.services.prepared_action_service import ReplaySemantics
from fleetops.application.services.verification_service import VerificationContract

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


def _verification(request: BaseModel, context: ToolPrepareContext) -> VerificationContract:
    assert isinstance(request, CreateFileInput)
    return VerificationContract(
        contract_id=f"workspace-file:{request.path}", required=True, owner="tool",
        method="workspace_content_hash", target_refs=(request.path,),
        success_criteria={"content_matches": True}, unavailable_policy="block",
    )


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
            authority_owner="workspace_port",
            replay_semantics=ReplaySemantics.NON_REPLAYABLE,
            verification_factory=_verification,
        )

    async def execute(self, request: BaseModel, context: ToolExecutionContext) -> ToolHandlerOutput:
        del context
        assert isinstance(request, CreateFileInput)
        change = await self._workspace.create(request.path, request.content, overwrite=request.overwrite)
        output = FileChangeOutput(
            path=change.path, operation=change.operation, before_hash=change.before_hash,
            after_hash=change.after_hash, diff=change.diff,
        )
        return ToolHandlerOutput(
            data=output.model_dump(mode="json"), model_text=change.diff,
            raw_output=change.diff, status=ToolStatus.SUCCESS,
            verification=ToolVerification(
                "passed", f"Workspace write committed with sha256={change.after_hash}."
            ),
        )


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    if dependencies.workspace is None:
        raise ValueError("workspace is not configured")
    return CreateFileTool(dependencies.workspace)
