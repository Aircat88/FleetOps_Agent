"""Atomic structured multi-file workspace patching."""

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

TOOL_NAME = "apply_patch"


class PatchFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    path: str = Field(min_length=1, max_length=4096)
    expected_hash: str | None = Field(default=None, min_length=64, max_length=64)
    content: str | None = Field(default=None, max_length=2_000_000)


class ApplyPatchInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    files: tuple[PatchFile, ...] = Field(min_length=1, max_length=100)


class PatchChangeOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    path: str
    operation: str
    before_hash: str | None
    after_hash: str | None
    diff: str


class ApplyPatchOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    changes: tuple[PatchChangeOutput, ...]


def _verification(request: BaseModel, context: ToolPrepareContext) -> VerificationContract:
    assert isinstance(request, ApplyPatchInput)
    paths = tuple(item.path for item in request.files)
    return VerificationContract(
        contract_id="workspace-patch:" + ",".join(paths), required=True, owner="tool",
        method="workspace_content_hashes", target_refs=paths,
        success_criteria={"all_content_matches": True}, unavailable_policy="block",
    )


class ApplyPatchTool(FleetOpsTool):
    name = TOOL_NAME
    description = "Atomically create, replace, or delete multiple workspace files after all content-hash checks pass."
    input_model = ApplyPatchInput
    output_model = ApplyPatchOutput

    def __init__(self, workspace: WorkspacePort) -> None:
        self._workspace = workspace

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name, description=self.description, input_model=self.input_model,
            output_model=self.output_model, read_only=False, concurrency_safe=False,
            exclusive=True, idempotent=False, risk=ToolRisk.MEDIUM, timeout_seconds=30,
            effect_kind=ToolEffectKind.WRITE, progress_kind=ToolProgressKind.WORKSPACE,
            convergence_group=ToolConvergenceGroup.LOCAL_EXECUTION, target_kind=ToolTargetKind.NONE,
            operation_family="workspace.patch", scope_description="set of workspace-relative files",
            authority_owner="workspace_port",
            replay_semantics=ReplaySemantics.NON_REPLAYABLE,
            verification_factory=_verification,
        )

    async def execute(self, request: BaseModel, context: ToolExecutionContext) -> ToolHandlerOutput:
        del context
        assert isinstance(request, ApplyPatchInput)
        if len({item.path for item in request.files}) != len(request.files):
            raise ValueError("patch paths must be unique")
        changes = await self._workspace.apply_patch({item.path: (item.expected_hash, item.content) for item in request.files})
        output = ApplyPatchOutput(changes=tuple(PatchChangeOutput(path=item.path, operation=item.operation, before_hash=item.before_hash, after_hash=item.after_hash, diff=item.diff) for item in changes))
        model_text = "\n".join(item.diff for item in changes)
        hashes = ",".join(item.after_hash or "deleted" for item in changes)
        return ToolHandlerOutput(
            data=output.model_dump(mode="json"), model_text=model_text,
            raw_output=model_text, status=ToolStatus.SUCCESS,
            verification=ToolVerification(
                "passed", f"Atomic workspace patch committed; result hashes={hashes}."
            ),
        )


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    if dependencies.workspace is None:
        raise ValueError("workspace is not configured")
    return ApplyPatchTool(dependencies.workspace)
