"""Structured multi-file workspace patching with explicit partial results."""

from pydantic import BaseModel, ConfigDict, Field

from fleetops.application.ports.workspace import FileChange, WorkspacePartialError, WorkspacePort
from fleetops.application.ports.remote_access import RemoteAccessError
from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.types import (
    ToolConvergenceGroup, ToolDefinition, ToolEffectKind,
    ToolErrorCategory, ToolErrorInfo, ToolExecutionContext, ToolHandlerOutput,
    ToolPrepareContext, ToolProgressKind, ToolRisk, ToolStatus, ToolTargetKind,
    ToolVerification, RepairOwner, RetryPolicy,
)
from fleetops.application.services.prepared_action_service import ReplaySemantics
from fleetops.application.services.verification_service import VerificationContract
from fleetops.tools.core.workspace_location import (
    LocalWorkspaceLocation, WorkspaceLocation, preview_with_file_changes,
    remote_workspace_snapshot, resolve_workspace, resolve_workspace_for_prepare,
)
from fleetops.infrastructure.workspace.content import file_change, sha256

TOOL_NAME = "apply_patch"


class PatchFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    path: str = Field(min_length=1, max_length=4096)
    expected_hash: str | None = Field(default=None, min_length=64, max_length=64)
    content: str | None = Field(default=None, max_length=2_000_000)


class ApplyPatchInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    files: tuple[PatchFile, ...] = Field(min_length=1, max_length=100)
    location: WorkspaceLocation = Field(default_factory=LocalWorkspaceLocation)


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
    incomplete_paths: tuple[str, ...] = ()
    effect_unknown: bool = False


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
    description = (
        "Create, replace, or delete a checked set of workspace files. Local workspaces commit "
        "atomically; remote workspaces report each file's final or unknown state."
    )
    input_model = ApplyPatchInput
    output_model = ApplyPatchOutput

    def __init__(self, workspace: WorkspacePort, remote_workspaces=None) -> None:
        self._workspace = workspace
        self._remote_workspaces = remote_workspaces

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name, description=self.description, input_model=self.input_model,
            output_model=self.output_model, read_only=False, concurrency_safe=False,
            exclusive=True, idempotent=False, risk=ToolRisk.MEDIUM, timeout_seconds=30,
            effect_kind=ToolEffectKind.WRITE, progress_kind=ToolProgressKind.WORKSPACE,
            convergence_group=ToolConvergenceGroup.LOCAL_EXECUTION, target_kind=ToolTargetKind.LOCATION,
            operation_family="workspace.patch", scope_description="set of workspace-relative files",
            authority_owner="workspace_port",
            replay_semantics=ReplaySemantics.NON_REPLAYABLE,
            verification_factory=_verification,
        )

    async def prepare(self, request: BaseModel, context: ToolPrepareContext):
        assert isinstance(request, ApplyPatchInput)
        if len({item.path for item in request.files}) != len(request.files):
            raise ValueError("patch paths must be unique")
        workspace = await resolve_workspace_for_prepare(
            request.location, context, self._workspace, self._remote_workspaces,
        )
        previews = []
        for item in request.files:
            try:
                before = (await workspace.read_bytes(item.path)).content
            except FileNotFoundError:
                before = None
            except RemoteAccessError as exc:
                if exc.code != "remote_file_not_found":
                    raise
                before = None
            if item.expected_hash is not None and (
                before is None or sha256(before) != item.expected_hash
            ):
                raise ValueError(f"file changed since it was read: {item.path}")
            if item.expected_hash is None and before is not None and item.content is not None:
                raise ValueError(f"new file already exists: {item.path}")
            previews.append(file_change(
                item.path, before, item.content.encode("utf-8") if item.content is not None else None,
            ))
        operation = await super().prepare(request, context)
        snapshot = await remote_workspace_snapshot(
            request.location, context, self._remote_workspaces,
        )
        return preview_with_file_changes(
            operation.model_copy(update={"execution_snapshot": snapshot}), tuple(previews),
        )

    async def execute(self, request: BaseModel, context: ToolExecutionContext) -> ToolHandlerOutput:
        assert isinstance(request, ApplyPatchInput)
        if len({item.path for item in request.files}) != len(request.files):
            raise ValueError("patch paths must be unique")
        workspace = await resolve_workspace(
            request.location, context, self._workspace, self._remote_workspaces,
        )
        try:
            changes = await workspace.apply_patch({
                item.path: (item.expected_hash, item.content) for item in request.files
            })
        except WorkspacePartialError as exc:
            output = ApplyPatchOutput(
                changes=tuple(_patch_change(item) for item in exc.completed),
                incomplete_paths=exc.incomplete_paths,
                effect_unknown=exc.effect_unknown,
            )
            model_text = "\n".join(item.diff for item in exc.completed)
            return ToolHandlerOutput(
                data=output.model_dump(mode="json"),
                model_text=model_text or "Remote patch did not complete for every file.",
                raw_output=model_text,
                status=ToolStatus.PARTIAL,
                error=ToolErrorInfo(
                    "remote_patch_partial_unknown" if exc.effect_unknown else "remote_patch_partial_failed",
                    ToolErrorCategory.REMOTE_EXECUTION,
                    "Remote patch did not complete for every file.",
                    failed_precondition="remote_patch_complete",
                    repair_owner=RepairOwner.RUNTIME if exc.effect_unknown else RepairOwner.MODEL,
                    retry_policy=RetryPolicy.NEVER,
                    required_change="Inspect the per-file result before proposing a new patch.",
                ),
                verification=ToolVerification(
                    "unavailable" if exc.effect_unknown else "failed",
                    "Remote patch stopped before every file reached a verified final state.",
                ),
            )
        output = ApplyPatchOutput(changes=tuple(_patch_change(item) for item in changes))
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
    return ApplyPatchTool(dependencies.workspace, dependencies.remote_workspaces)


def _patch_change(item: FileChange) -> PatchChangeOutput:
    return PatchChangeOutput(
        path=item.path,
        operation=item.operation,
        before_hash=item.before_hash,
        after_hash=item.after_hash,
        diff=item.diff,
    )
