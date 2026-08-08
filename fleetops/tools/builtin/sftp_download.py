"""Remote SFTP to workspace download with atomic local placement."""

from pydantic import BaseModel, ConfigDict, Field

from fleetops.application.ports.remote_access import RemoteAccess
from fleetops.application.ports.workspace import WorkspacePort
from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.types import (
    ToolConvergenceGroup, ToolDefinition, ToolDirective, ToolEffectKind,
    ToolExecutionContext, ToolHandlerOutcome, ToolHandlerOutput, ToolProgressKind,
    ToolRisk, ToolStatus, ToolTargetKind,
)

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
        )

    async def execute(self, request: BaseModel, context: ToolExecutionContext) -> ToolHandlerOutcome:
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
        return ToolHandlerOutcome(ToolHandlerOutput(data=output.model_dump(mode="json"), model_text=f"SFTP download completed: {result.machine_id}:{result.remote_path} -> {change.path} sha256={result.sha256}", raw_output=change.diff, status=ToolStatus.SUCCESS), ToolDirective.CONTINUE_REASONING)


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    if dependencies.workspace is None:
        raise ValueError("workspace is not configured")
    return SFTPDownloadTool(dependencies.workspace, dependencies.remote_access)
