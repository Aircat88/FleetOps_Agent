"""Create a UTF-8 workspace file."""

from pydantic import BaseModel, ConfigDict, Field, field_validator

from fleetops.application.ports.workspace import WorkspacePort
from fleetops.application.ports.remote_access import RemoteAccessError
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
from fleetops.infrastructure.workspace.content import file_change

TOOL_NAME = "create_file"


class CreateFileInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    path: str = Field(min_length=1, max_length=4096)
    location: WorkspaceLocation = Field(default_factory=LocalWorkspaceLocation)
    content: str = Field(max_length=2_000_000)
    overwrite: bool = False

    @field_validator("overwrite")
    @classmethod
    def create_must_not_overwrite(cls, value: bool) -> bool:
        if value:
            raise ValueError("create_file only creates a previously absent file; use edit_file or apply_patch to replace content")
        return value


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
            operation_family="workspace.create", scope_description="workspace-relative file",
            authority_owner="workspace_port",
            replay_semantics=ReplaySemantics.NON_REPLAYABLE,
            verification_factory=_verification,
        )

    async def prepare(self, request: BaseModel, context: ToolPrepareContext):
        assert isinstance(request, CreateFileInput)
        workspace = await resolve_workspace_for_prepare(
            request.location, context, self._workspace, self._remote_workspaces,
        )
        try:
            await workspace.read_bytes(request.path)
        except FileNotFoundError:
            pass
        except RemoteAccessError as exc:
            if exc.code != "remote_file_not_found":
                raise
        else:
            raise ValueError("destination already exists")
        operation = await super().prepare(request, context)
        snapshot = await remote_workspace_snapshot(
            request.location, context, self._remote_workspaces,
        )
        return preview_with_file_changes(
            operation.model_copy(update={"execution_snapshot": snapshot}),
            (file_change(request.path, None, request.content.encode("utf-8")),),
        )

    async def execute(self, request: BaseModel, context: ToolExecutionContext) -> ToolHandlerOutput:
        assert isinstance(request, CreateFileInput)
        workspace = await resolve_workspace(
            request.location, context, self._workspace, self._remote_workspaces,
        )
        change = await workspace.create(request.path, request.content, overwrite=request.overwrite)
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
    return CreateFileTool(dependencies.workspace, dependencies.remote_workspaces)
