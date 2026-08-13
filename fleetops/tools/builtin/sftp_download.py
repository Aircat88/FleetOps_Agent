"""Remote SFTP to workspace download with atomic local placement."""

from pydantic import BaseModel, ConfigDict, Field

from fleetops.application.ports.remote_access import RemoteAccess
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

TOOL_NAME = "sftp_download"


class SFTPDownloadInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    target_ids: tuple[str, ...] = Field(min_length=1, max_length=1)
    remote_path: str = Field(min_length=1, max_length=4096)
    local_path: str = Field(min_length=1, max_length=4096)
    expected_remote_hash: str | None = Field(default=None, min_length=64, max_length=64)
    overwrite: bool = False


class SFTPDownloadOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    machine_id: str
    remote_path: str
    local_path: str
    byte_count: int
    sha256: str
    operation: str
    before_hash: str | None
    after_hash: str | None
    local_diff: str


def _verification(request: BaseModel, context: ToolPrepareContext) -> VerificationContract:
    assert isinstance(request, SFTPDownloadInput)
    return VerificationContract(
        contract_id=f"sftp-download:{request.local_path}", required=True, owner="tool",
        method="workspace_content_hash", target_refs=(request.local_path,),
        success_criteria={"equals_remote_hash": True}, unavailable_policy="block",
    )


class SFTPDownloadTool(FleetOpsTool):
    name = TOOL_NAME
    description = "Download one remote file from one selected machine and atomically place it inside the workspace."
    input_model = SFTPDownloadInput
    output_model = SFTPDownloadOutput

    def __init__(self, workspace: WorkspacePort, remote: RemoteAccess) -> None:
        self._workspace = workspace
        self._remote = remote

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name, description=self.description, input_model=self.input_model,
            output_model=self.output_model, read_only=False, concurrency_safe=False,
            exclusive=True, idempotent=False, risk=ToolRisk.MEDIUM, timeout_seconds=120,
            effect_kind=ToolEffectKind.WRITE, progress_kind=ToolProgressKind.FILE_TRANSFER,
            convergence_group=ToolConvergenceGroup.REMOTE_EXECUTION,
            target_kind=ToolTargetKind.HOST_SET, operation_family="sftp.download",
            scope_description="one selected machine and one workspace file",
            authority_owner="remote_access",
            replay_semantics=ReplaySemantics.NON_REPLAYABLE,
            verification_factory=_verification,
        )

    async def execute(self, request: BaseModel, context: ToolExecutionContext) -> ToolHandlerOutput:
        assert isinstance(request, SFTPDownloadInput)
        result = await self._remote.download(context.target_ids[0], request.remote_path)
        if result.content is None:
            raise RuntimeError("SFTP download returned no content")
        if request.expected_remote_hash is not None and result.sha256 != request.expected_remote_hash:
            raise ValueError("remote file hash does not match the frozen request")
        change = await self._workspace.create_bytes(request.local_path, result.content, overwrite=request.overwrite)
        output = SFTPDownloadOutput(
            machine_id=result.machine_id,
            remote_path=result.remote_path,
            local_path=change.path,
            byte_count=result.byte_count,
            sha256=result.sha256,
            operation=change.operation,
            before_hash=change.before_hash,
            after_hash=change.after_hash,
            local_diff=change.diff,
        )
        return ToolHandlerOutput(
            data=output.model_dump(mode="json"),
            model_text=f"SFTP download completed: {result.machine_id}:{result.remote_path} -> {change.path} sha256={result.sha256}",
            raw_output=change.diff, status=ToolStatus.SUCCESS,
            verification=ToolVerification(
                "passed", f"Downloaded bytes and workspace file share sha256={result.sha256}."
            ),
        )


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    if dependencies.workspace is None:
        raise ValueError("workspace is not configured")
    return SFTPDownloadTool(dependencies.workspace, dependencies.remote_access)
