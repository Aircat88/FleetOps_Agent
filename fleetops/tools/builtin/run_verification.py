"""Run a declared project verification through the frozen local execution path."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from fleetops.application.ports.local_execution import LocalExecutionAction, LocalExecutionPort, LocalProcessStatus
from fleetops.application.ports.policy import CapabilityProtocol
from fleetops.application.services.prepared_action_service import ReplaySemantics
from fleetops.application.services.verification_catalog import VerificationCatalog, VerificationCatalogError
from fleetops.application.services.verification_service import VerificationContract
from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.types import (
    RepairOwner,
    RetryPolicy,
    ToolConvergenceGroup,
    ToolDefinition,
    ToolEffectKind,
    ToolEffectMode,
    ToolErrorCategory,
    ToolErrorInfo,
    ToolExecutionContext,
    ToolHandlerOutput,
    ToolPrepareContext,
    ToolProgressKind,
    ToolRisk,
    ToolStatus,
    ToolTargetKind,
    ToolVerification,
)
from fleetops.tools.prompts.verification import DESCRIPTION


TOOL_NAME = "run_verification"


class RunVerificationInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["test", "lint", "build", "typecheck", "custom_declared"]
    command_id: str = Field(min_length=1, max_length=128)

    # Properties are intentionally not JSON schema fields. The Runtime resolves the exact
    # command from the project declaration before it freezes local execution.
    @property
    def action(self) -> Literal["start"]:
        return "start"

    @property
    def shell_dialect(self) -> Literal["powershell"]:
        return "powershell"

    @property
    def retention_scope(self) -> Literal["run"]:
        return "run"

    @property
    def process_id(self) -> None:
        return None


class RunVerificationOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str
    command_id: str
    command: str
    working_directory: str
    status: Literal["passed", "failed", "timeout", "cancelled", "unavailable"]
    exit_code: int | None = None
    duration_ms: int = Field(ge=0)
    stdout: str = ""
    stderr: str = ""
    output_truncated: bool = False
    error_code: str | None = None


class RunVerificationTool(FleetOpsTool):
    name = TOOL_NAME
    description = DESCRIPTION
    input_model = RunVerificationInput
    output_model = RunVerificationOutput

    def __init__(self, execution: LocalExecutionPort, catalog: VerificationCatalog) -> None:
        self._execution = execution
        self._catalog = catalog

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name, description=self.description, input_model=self.input_model,
            output_model=self.output_model, read_only=False, concurrency_safe=False,
            exclusive=True, idempotent=False, risk=ToolRisk.MEDIUM, timeout_seconds=1830,
            effect_kind=ToolEffectKind.DYNAMIC, effect_mode=ToolEffectMode.DYNAMIC,
            progress_kind=ToolProgressKind.LOCAL_EXECUTION,
            convergence_group=ToolConvergenceGroup.LOCAL_EXECUTION,
            protocol=CapabilityProtocol.LOCAL_SHELL, target_kind=ToolTargetKind.NONE,
            operation_family="workspace.verification", scope_description="one declared project verification command",
            authority_owner="verification_catalog_and_local_execution",
            replay_semantics=ReplaySemantics.NON_REPLAYABLE,
            verification_factory=_verification,
        )

    async def prepare(self, request: BaseModel, context: ToolPrepareContext):
        assert isinstance(request, RunVerificationInput)
        try:
            declaration = self._catalog.resolve(
                context.workspace_root, command_id=request.command_id, kind=request.kind,
            )
        except VerificationCatalogError:
            # Permission normalization already returns the same controlled error. This call
            # preserves the invariant if the declaration changes between preflight and prepare.
            raise
        operation = await super().prepare(request, context)
        return operation.model_copy(update={
            "normalized_arguments": {
                **request.model_dump(mode="json"), "resolved_command": declaration.command,
                "resolved_working_directory": declaration.working_directory,
                "resolved_timeout_seconds": declaration.timeout_seconds,
            },
        })

    async def execute(self, request: BaseModel, context: ToolExecutionContext) -> ToolHandlerOutput:
        assert isinstance(request, RunVerificationInput)
        try:
            declaration = self._catalog.resolve(
                context.workspace_root, command_id=request.command_id, kind=request.kind,
            )
        except VerificationCatalogError as exc:
            return self._unavailable(request, exc)
        frozen = context.local_execution
        if frozen is None or frozen.action is not LocalExecutionAction.START:
            return self._unavailable(request, VerificationCatalogError("verification_not_normalized", "Verification did not receive a frozen local execution"))
        observation = await self._execution.start(frozen)
        status = _status(observation.status, observation.exit_code)
        output = RunVerificationOutput(
            kind=request.kind, command_id=request.command_id, command=declaration.command,
            working_directory=declaration.working_directory, status=status,
            exit_code=observation.exit_code, duration_ms=observation.duration_ms,
            stdout=observation.stdout[-32_000:], stderr=observation.stderr[-32_000:],
            output_truncated=len(observation.stdout) > 32_000 or len(observation.stderr) > 32_000,
            error_code=observation.reason_code,
        )
        if status == "passed":
            result_status, error, verification = ToolStatus.SUCCESS, None, ToolVerification("passed", f"Declared {request.kind} verification passed with exit code 0.")
        elif status == "cancelled":
            result_status = ToolStatus.CANCELLED
            error = ToolErrorInfo("verification_cancelled", ToolErrorCategory.CANCELLED, "Verification was cancelled", failed_precondition="run_cancelled", repair_owner=RepairOwner.NONE, retry_policy=RetryPolicy.NEVER, required_change="Start a new run only if verification is still needed.")
            verification = ToolVerification("unavailable", "Verification was cancelled before a result was known.")
        elif status == "timeout":
            result_status = ToolStatus.FAILED
            error = _error("verification_timeout", ToolErrorCategory.TIMEOUT, "Verification exceeded its allowed time")
            verification = ToolVerification("failed", "Verification timed out.")
        else:
            result_status = ToolStatus.FAILED
            error = _error(observation.reason_code or "verification_failed", ToolErrorCategory.LOCAL_EXECUTION, "Declared verification failed")
            verification = ToolVerification("failed", "Verification did not pass.")
        return ToolHandlerOutput(
            data=output.model_dump(mode="json"),
            model_text=f"Verification {request.command_id} {status}; exit={observation.exit_code}.",
            raw_output=output.stdout + ("\n[stderr]\n" + output.stderr if output.stderr else ""),
            status=result_status, error=error, verification=verification,
        )

    @staticmethod
    def _unavailable(request: RunVerificationInput, exc: VerificationCatalogError) -> ToolHandlerOutput:
        output = RunVerificationOutput(
            kind=request.kind, command_id=request.command_id, command="", working_directory="",
            status="unavailable", error_code=exc.code,
        )
        return ToolHandlerOutput(
            data=output.model_dump(mode="json"), model_text=exc.safe_message,
            status=ToolStatus.FAILED,
            error=ToolErrorInfo(
                exc.code, ToolErrorCategory.VALIDATION, exc.safe_message,
                failed_precondition="declared_verification_available", repair_owner=RepairOwner.USER,
                retry_policy=RetryPolicy.AFTER_USER_ACTION,
                required_change="Add or repair the project's fleetops.verification.json declaration.",
            ),
            verification=ToolVerification("unavailable", exc.safe_message),
        )


def _verification(request: BaseModel, context: ToolPrepareContext) -> VerificationContract:
    assert isinstance(request, RunVerificationInput)
    return VerificationContract(
        contract_id=f"project-verification:{context.source_call_id}", required=True, owner="tool",
        method="declared_local_verification", target_refs=(request.command_id,),
        success_criteria={"kind": request.kind, "exit_code": 0}, unavailable_policy="block",
    )


def _status(value: LocalProcessStatus, exit_code: int | None) -> Literal["passed", "failed", "timeout", "cancelled"]:
    if value is LocalProcessStatus.EXITED and exit_code == 0:
        return "passed"
    if value is LocalProcessStatus.TIMEOUT:
        return "timeout"
    if value is LocalProcessStatus.CANCELLED:
        return "cancelled"
    return "failed"


def _error(code: str, category: ToolErrorCategory, message: str) -> ToolErrorInfo:
    return ToolErrorInfo(code, category, message, failed_precondition=code, repair_owner=RepairOwner.MODEL, retry_policy=RetryPolicy.AFTER_FACT_CHANGE, required_change="Establish a changed verification fact before retrying.")


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    if dependencies.local_execution is None or dependencies.verification_catalog is None:
        raise ValueError("Verification dependencies are not configured")
    return RunVerificationTool(dependencies.local_execution, dependencies.verification_catalog)
