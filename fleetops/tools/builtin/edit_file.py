"""Hash-guarded exact text editing."""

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
from fleetops.tools.core.workspace_location import (
    LocalWorkspaceLocation, WorkspaceLocation, preview_with_file_changes,
    remote_workspace_snapshot, resolve_workspace, resolve_workspace_for_prepare,
)
from fleetops.infrastructure.workspace.content import decode_content, encode_content, file_change

TOOL_NAME = "edit_file"


class EditFileInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    path: str = Field(min_length=1, max_length=4096)
    location: WorkspaceLocation = Field(default_factory=LocalWorkspaceLocation)
    old_text: str = Field(min_length=1, max_length=1_000_000)
    new_text: str = Field(max_length=1_000_000)
    expected_hash: str = Field(min_length=64, max_length=64)


class EditFileOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    path: str
    operation: str
    before_hash: str | None
    after_hash: str | None
    diff: str


def _verification(request: BaseModel, context: ToolPrepareContext) -> VerificationContract:
    assert isinstance(request, EditFileInput)
    return VerificationContract(
        contract_id=f"workspace-file:{request.path}", required=True, owner="tool",
        method="workspace_content_hash", target_refs=(request.path,),
        success_criteria={"new_text_present": True}, unavailable_policy="block",
    )


class EditFileTool(FleetOpsTool):
    name = TOOL_NAME
    description = "Replace one exact unique text occurrence in a previously read workspace file using its content hash."
    input_model = EditFileInput
    output_model = EditFileOutput

    def __init__(self, workspace: WorkspacePort, remote_workspaces=None) -> None:
        self._workspace = workspace
        self._remote_workspaces = remote_workspaces

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name, description=self.description, input_model=self.input_model,
            output_model=self.output_model, read_only=False, concurrency_safe=False,
            exclusive=True, idempotent=False, risk=ToolRisk.MEDIUM, timeout_seconds=15,
            effect_kind=ToolEffectKind.WRITE, progress_kind=ToolProgressKind.WORKSPACE,
            convergence_group=ToolConvergenceGroup.LOCAL_EXECUTION, target_kind=ToolTargetKind.LOCATION,
            operation_family="workspace.edit", scope_description="workspace-relative file",
            authority_owner="workspace_port",
            replay_semantics=ReplaySemantics.NON_REPLAYABLE,
            verification_factory=_verification,
        )

    async def prepare(self, request: BaseModel, context: ToolPrepareContext):
        assert isinstance(request, EditFileInput)
        workspace = await resolve_workspace_for_prepare(
            request.location, context, self._workspace, self._remote_workspaces,
        )
        before = await workspace.read_bytes(request.path, expected_hash=request.expected_hash)
        text, encoding, bom = decode_content(before.content)
        if text.count(request.old_text) != 1:
            raise ValueError("old text must match exactly once")
        after = encode_content(text.replace(request.old_text, request.new_text, 1), encoding, bom)
        operation = await super().prepare(request, context)
        snapshot = await remote_workspace_snapshot(
            request.location, context, self._remote_workspaces,
        )
        return preview_with_file_changes(
            operation.model_copy(update={"execution_snapshot": snapshot}),
            (file_change(request.path, before.content, after),),
        )

    async def execute(self, request: BaseModel, context: ToolExecutionContext) -> ToolHandlerOutput:
        assert isinstance(request, EditFileInput)
        workspace = await resolve_workspace(
            request.location, context, self._workspace, self._remote_workspaces,
        )
        change = await workspace.edit(request.path, request.old_text, request.new_text, expected_hash=request.expected_hash)
        output = EditFileOutput(path=change.path, operation=change.operation, before_hash=change.before_hash, after_hash=change.after_hash, diff=change.diff)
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
    return EditFileTool(dependencies.workspace, dependencies.remote_workspaces)
