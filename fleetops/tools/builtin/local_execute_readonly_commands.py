"""Structured, allowlisted local PowerShell fact collection."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from fleetops.application.ports.local_execution import (
    LocalExecutionAction,
    LocalExecutionPort,
    LocalProcessObservation,
    LocalProcessStatus,
)
from fleetops.application.ports.policy import CapabilityProtocol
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
)
from fleetops.tools.prompts.local_readonly import DESCRIPTION


TOOL_NAME = "local_execute_readonly_commands"
_ALLOWED = frozenset({
    "get-childitem", "get-content", "select-string", "get-item", "test-path",
    "get-process", "get-service", "get-command", "git", "rg", "python", "py",
    "node", "npm", "npx", "tsc",
})
_FORBIDDEN_TOKENS = frozenset({";", "|", "||", "&&", "&", ">", ">>", "<", "`"})


class LocalReadOnlyCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    executable: str = Field(min_length=2, max_length=64)
    arguments: tuple[str, ...] = Field(default=(), max_length=24)
    purpose: str = Field(min_length=1, max_length=300)

    @field_validator("executable")
    @classmethod
    def check_executable(cls, value: str) -> str:
        normalized = value.lower().strip()
        if normalized not in _ALLOWED:
            raise ValueError("executable is not in the structured read-only allowlist")
        return normalized

    @field_validator("arguments")
    @classmethod
    def check_arguments(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        for value in values:
            if not value or len(value) > 1024:
                raise ValueError("command arguments must be non-empty and bounded")
            if any(token in value for token in _FORBIDDEN_TOKENS) or "\n" in value or "\r" in value:
                raise ValueError("shell control syntax is not allowed in structured arguments")
        return values


class LocalExecuteReadOnlyInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    commands: tuple[LocalReadOnlyCommand, ...] = Field(min_length=1, max_length=1)
    working_directory: str | None = None

    @property
    def command_text(self) -> str:
        command = self.commands[0]
        return " ".join(_quote(value) for value in (command.executable, *command.arguments))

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


class LocalReadOnlyCommandResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    executable: str
    arguments: tuple[str, ...]
    purpose: str
    status: Literal["completed", "failed", "timeout", "cancelled"]
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    duration_ms: int = Field(ge=0)
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    error_code: str | None = None


class LocalExecuteReadOnlyOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    results: tuple[LocalReadOnlyCommandResult, ...]


class LocalExecuteReadOnlyCommandsTool(FleetOpsTool):
    name = TOOL_NAME
    description = DESCRIPTION
    input_model = LocalExecuteReadOnlyInput
    output_model = LocalExecuteReadOnlyOutput

    def __init__(self, execution: LocalExecutionPort) -> None:
        self._execution = execution

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name, description=self.description, input_model=self.input_model,
            output_model=self.output_model, read_only=False, concurrency_safe=False,
            exclusive=True, idempotent=False, risk=ToolRisk.LOW, timeout_seconds=120,
            effect_kind=ToolEffectKind.DYNAMIC, effect_mode=ToolEffectMode.DYNAMIC,
            progress_kind=ToolProgressKind.LOCAL_EXECUTION,
            convergence_group=ToolConvergenceGroup.LOCAL_EXECUTION,
            protocol=CapabilityProtocol.LOCAL_SHELL, target_kind=ToolTargetKind.NONE,
            operation_family="local.structured_read", scope_description="one allowlisted local read-only command",
            authority_owner="local_execution_runtime",
            verification_factory=_verification,
        )

    async def execute(self, request: BaseModel, context: ToolExecutionContext) -> ToolHandlerOutput:
        assert isinstance(request, LocalExecuteReadOnlyInput)
        frozen = context.local_execution
        if frozen is None or frozen.action is not LocalExecutionAction.START:
            return self._failure("local_execution_not_normalized", "Local read-only execution is missing its frozen operation")
        observation = await self._execution.start(frozen)
        command = request.commands[0]
        result = _project(command, observation)
        output = LocalExecuteReadOnlyOutput(results=(result,))
        if result.status == "completed" and result.exit_code == 0:
            status, error = ToolStatus.SUCCESS, None
        elif result.status == "cancelled":
            status, error = ToolStatus.CANCELLED, ToolErrorInfo(
                "local_process_cancelled", ToolErrorCategory.CANCELLED,
                "The local read-only command was cancelled", failed_precondition="run_cancelled",
                repair_owner=RepairOwner.NONE, retry_policy=RetryPolicy.NEVER,
                required_change="Start a new run only if the user still needs this fact.",
            )
        elif result.status == "timeout":
            status, error = ToolStatus.FAILED, _error("local_process_timeout", ToolErrorCategory.TIMEOUT, "Local read-only command timed out")
        else:
            status, error = ToolStatus.FAILED, _error(result.error_code or "local_read_failed", ToolErrorCategory.LOCAL_EXECUTION, "Local read-only command failed")
        return ToolHandlerOutput(
            data=output.model_dump(mode="json"), model_text=_model_text(result),
            raw_output=(result.stdout + ("\n[stderr]\n" + result.stderr if result.stderr else "")),
            status=status, error=error,
        )

    @staticmethod
    def _failure(code: str, message: str) -> ToolHandlerOutput:
        return ToolHandlerOutput(
            data={}, model_text=message, status=ToolStatus.FAILED,
            error=_error(code, ToolErrorCategory.INTERNAL, message),
        )


def _quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _verification(request: BaseModel, context: ToolPrepareContext) -> VerificationContract:
    assert isinstance(request, LocalExecuteReadOnlyInput)
    return VerificationContract(
        contract_id=f"local-structured-read:{context.source_call_id}", required=True,
        owner="tool", method="process_observation", target_refs=(request.commands[0].executable,),
        success_criteria={"exit_code": 0, "command_is_allowlisted": True}, unavailable_policy="block",
    )


def _project(command: LocalReadOnlyCommand, value: LocalProcessObservation) -> LocalReadOnlyCommandResult:
    status = "completed"
    if value.status is LocalProcessStatus.TIMEOUT:
        status = "timeout"
    elif value.status is LocalProcessStatus.CANCELLED:
        status = "cancelled"
    elif value.status is not LocalProcessStatus.EXITED or value.exit_code != 0:
        status = "failed"
    return LocalReadOnlyCommandResult(
        executable=command.executable, arguments=command.arguments, purpose=command.purpose,
        status=status, exit_code=value.exit_code, stdout=value.stdout[-32_000:], stderr=value.stderr[-32_000:],
        duration_ms=value.duration_ms, stdout_truncated=len(value.stdout) > 32_000,
        stderr_truncated=len(value.stderr) > 32_000, error_code=value.reason_code,
    )


def _error(code: str, category: ToolErrorCategory, message: str) -> ToolErrorInfo:
    return ToolErrorInfo(
        code, category, message, failed_precondition=code,
        repair_owner=RepairOwner.MODEL, retry_policy=RetryPolicy.AFTER_FACT_CHANGE,
        required_change="Obtain a changed local fact before retrying.",
    )


def _model_text(result: LocalReadOnlyCommandResult) -> str:
    return (
        f"{result.executable} completed with exit={result.exit_code} ({result.duration_ms}ms).\n"
        f"{result.stdout[-2000:]}{result.stderr[-2000:]}"
    )


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    if dependencies.local_execution is None:
        raise ValueError("local execution is not configured")
    return LocalExecuteReadOnlyCommandsTool(dependencies.local_execution)
