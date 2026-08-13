"""Hash-guarded workspace to remote SFTP upload."""

from pydantic import BaseModel, ConfigDict, Field, model_validator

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

TOOL_NAME = "sftp_upload"


class SFTPUploadInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    target_ids: tuple[str, ...] = Field(min_length=1, max_length=1)
    local_path: str = Field(min_length=1, max_length=4096)
    remote_path: str = Field(min_length=1, max_length=4096)
    expected_local_hash: str = Field(min_length=64, max_length=64)
    overwrite: bool = False


class SFTPTransferOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    machine_id: str
    remote_path: str
    local_path: str
    byte_count: int
    sha256: str
    dispatch_status: str
    effect_status: str
    error_code: str | None = None


def _verification(request: BaseModel, context: ToolPrepareContext) -> VerificationContract:
    assert isinstance(request, SFTPUploadInput)
    return VerificationContract(
        contract_id=f"sftp-upload:{request.remote_path}", required=True, owner="tool",
        method="remote_sha256", target_refs=request.target_ids,
        success_criteria={"equals_local_hash": request.expected_local_hash},
        unavailable_policy="block",
    )


class SFTPUploadTool(FleetOpsTool):
    name = TOOL_NAME
    description = "Upload one previously read workspace file to one selected machine using SFTP and verify its hash."
    input_model = SFTPUploadInput
    output_model = SFTPTransferOutput

    def __init__(self, workspace: WorkspacePort, remote: RemoteAccess) -> None:
        self._workspace = workspace
        self._remote = remote

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name, description=self.description, input_model=self.input_model,
            output_model=self.output_model, read_only=False, concurrency_safe=False,
            exclusive=True, idempotent=False, risk=ToolRisk.HIGH, timeout_seconds=120,
            effect_kind=ToolEffectKind.WRITE, progress_kind=ToolProgressKind.FILE_TRANSFER,
            convergence_group=ToolConvergenceGroup.REMOTE_EXECUTION,
            target_kind=ToolTargetKind.HOST_SET, operation_family="sftp.upload",
            scope_description="one selected machine and one remote path",
            authority_owner="remote_access",
            replay_semantics=ReplaySemantics.NON_REPLAYABLE,
            verification_factory=_verification,
        )

    async def execute(self, request: BaseModel, context: ToolExecutionContext) -> ToolHandlerOutput:
        assert isinstance(request, SFTPUploadInput)
        local = await self._workspace.read_bytes(request.local_path, expected_hash=request.expected_local_hash)
        result = await self._remote.upload(context.target_ids[0], request.remote_path, local.content, overwrite=request.overwrite)
        output = SFTPTransferOutput(
            machine_id=result.machine_id, remote_path=result.remote_path,
            local_path=local.path, byte_count=result.byte_count, sha256=result.sha256,
            dispatch_status=result.dispatch_status.value, effect_status=result.effect_status.value,
            error_code=result.error_code,
        )
        status = ToolStatus.SUCCESS if result.error_code is None else ToolStatus.PARTIAL
        verified = result.error_code is None and result.sha256 == request.expected_local_hash
        return ToolHandlerOutput(
            data=output.model_dump(mode="json"),
            model_text=f"SFTP upload {result.effect_status.value}: {local.path} -> {result.machine_id}:{result.remote_path} sha256={result.sha256}",
            status=status,
            verification=ToolVerification(
                "passed" if verified else "failed",
                (f"Remote sha256 matches frozen local sha256={result.sha256}."
                 if verified else "Remote upload hash or effect status did not satisfy the frozen contract."),
            ),
        )


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    if dependencies.workspace is None:
        raise ValueError("workspace is not configured")
    return SFTPUploadTool(dependencies.workspace, dependencies.remote_access)
