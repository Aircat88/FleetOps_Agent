"""Governed local command execution over the stable application Port."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from fleetops.application.ports.local_execution import (
    LocalExecutionAction,
    LocalExecutionPort,
    LocalProcessObservation,
    LocalProcessStatus,
)
from fleetops.application.ports.policy import CapabilityProtocol
from fleetops.application.services.prepared_action_service import ReplaySemantics
from fleetops.application.services.verification_service import VerificationContract
from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.types import (
    ToolDefinition,
    ToolConvergenceGroup,
    ToolErrorCategory,
    ToolErrorInfo,
    ToolExecutionContext,
    ToolHandlerOutput,
    ToolPrepareContext,
    ToolRisk,
    ToolEffectKind,
    ToolEffectMode,
    ToolProgressKind,
    ToolStatus,
    ToolTargetKind,
    ToolVerification,
)


TOOL_NAME = "local_execute_command"
TOOL_DESCRIPTION = (
    "Run governed local PowerShell operations for terminal tasks and environment fact "
    "investigation. Start, observe, or kill a Session-owned local Windows command. The Runtime "
    "parses each start call before dispatch: independent run-scoped calls proven read-only may be "
    "submitted together, while write, unknown-effect, session-retained, observe, and kill calls "
    "must be submitted alone. The first call "
    "starts a process and may return a stable process_id while it is running. Later turns in "
    "the same Session may observe or kill that process only when the start call explicitly sets "
    "retention_scope=session. The safe default retention_scope=run is settled when the current "
    "turn ends. Workspace-confined low-risk effects can run directly; environment-level and "
    "unknown effects require exact approval. A preparation error with repair_owner=runtime must "
    "not be retried with command variations; report its stage and correlation_id. Software and "
    "language differences belong in command "
    "parameters and multi-step investigation, not separate domain Tools."
)


class LocalExecuteInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    command_text: str = Field(default="", max_length=4096)
    working_directory: str | None = None
    process_id: str | None = Field(default=None, min_length=16, max_length=128)
    action: Literal["start", "observe", "kill"] | None = None
    shell_dialect: Literal["powershell"] = "powershell"
    retention_scope: Literal["run", "session"] = "run"

    @model_validator(mode="after")
    def validate_action_shape(self) -> LocalExecuteInput:
        action = self.action or (
            "observe" if self.process_id is not None else "start"
        )
        if action == "start":
            if not self.command_text.strip():
                raise ValueError("command_text is required when starting a process")
            if self.process_id is not None:
                raise ValueError("process_id cannot be supplied when starting a process")
        elif self.process_id is None:
            raise ValueError("process_id is required when observing or killing a process")
        return self


class LocalExecuteOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["running", "exited", "killed", "timeout", "cancelled", "error"]
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    process_id: str | None = None
    pid: int | None = None
    elapsed_ms: int = 0
    duration_ms: int = 0
    reason_code: str | None = None


def _verification(request: BaseModel, context: ToolPrepareContext) -> VerificationContract:
    assert isinstance(request, LocalExecuteInput)
    action = request.action or ("observe" if request.process_id else "start")
    return VerificationContract(
        contract_id=f"local-process:{context.source_call_id}",
        required=action != "observe", owner="tool", method="process_observation",
        target_refs=((request.process_id or context.source_call_id),),
        success_criteria={"operation": action, "known_exit_state": True},
        unavailable_policy="block",
    )


class LocalExecuteCommandTool(FleetOpsTool):
    def __init__(self, execution: LocalExecutionPort) -> None:
        self._execution = execution

    @property
    def name(self) -> str:
        return TOOL_NAME

    @property
    def description(self) -> str:
        return TOOL_DESCRIPTION

    @property
    def input_model(self) -> type[BaseModel]:
        return LocalExecuteInput

    @property
    def output_model(self) -> type[BaseModel]:
        return LocalExecuteOutput

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=TOOL_NAME,
            description=TOOL_DESCRIPTION,
            input_model=LocalExecuteInput,
            output_model=LocalExecuteOutput,
            read_only=False,
            concurrency_safe=False,
            exclusive=True,
            idempotent=False,
            risk=ToolRisk.MEDIUM,
            timeout_seconds=300.0,
            effect_kind=ToolEffectKind.DYNAMIC,
            effect_mode=ToolEffectMode.DYNAMIC,
            progress_kind=ToolProgressKind.LOCAL_EXECUTION,
            convergence_group=ToolConvergenceGroup.LOCAL_EXECUTION,
            protocol=CapabilityProtocol.LOCAL_SHELL,
            target_kind=ToolTargetKind.NONE,
            operation_family="local.shell",
            scope_description="Execute one frozen local PowerShell operation in Session scope.",
            authority_owner="local_execution_runtime",
            replay_semantics=ReplaySemantics.NON_REPLAYABLE,
            verification_factory=_verification,
            max_attempts=1,
        )

    async def execute(
        self,
        validated_input: BaseModel,
        context: ToolExecutionContext,
    ) -> ToolHandlerOutput:
        del validated_input
        execution = context.local_execution
        if execution is None:
            return self._failed(
                "local_execution_not_normalized",
                ToolErrorCategory.INTERNAL,
                "Local execution is missing its frozen governance object",
            )
        if execution.action is LocalExecutionAction.START:
            observation = await self._execution.start(execution)
        elif execution.action is LocalExecutionAction.OBSERVE:
            observation = await self._execution.observe(execution)
        else:
            observation = await self._execution.kill(execution)
        return self._outcome(execution.action, observation)

    @classmethod
    def _outcome(
        cls,
        action: LocalExecutionAction,
        observation: LocalProcessObservation,
    ) -> ToolHandlerOutput:
        output = LocalExecuteOutput(
            status=observation.status.value,
            exit_code=observation.exit_code,
            stdout=observation.stdout,
            stderr=observation.stderr,
            process_id=observation.process_id,
            pid=observation.pid,
            elapsed_ms=observation.elapsed_ms,
            duration_ms=observation.duration_ms,
            reason_code=observation.reason_code,
        )
        status, error = cls._operation_status(action, observation)
        return ToolHandlerOutput(
            data=output.model_dump(mode="json"),
            model_text=cls._format_model_text(output),
            raw_output=cls._raw_output(output),
            status=status,
            error=error,
            verification=ToolVerification(
                ("passed" if status is ToolStatus.SUCCESS
                 and observation.status is not LocalProcessStatus.RUNNING
                 else "unavailable" if observation.status is LocalProcessStatus.RUNNING
                 else "failed"),
                f"Local process observation status={observation.status.value}.",
            ),
        )

    @staticmethod
    def _operation_status(
        action: LocalExecutionAction,
        observation: LocalProcessObservation,
    ) -> tuple[ToolStatus, ToolErrorInfo | None]:
        if observation.status is LocalProcessStatus.RUNNING:
            return ToolStatus.SUCCESS, None
        if observation.status is LocalProcessStatus.EXITED:
            if observation.exit_code == 0:
                return ToolStatus.SUCCESS, None
            return LocalExecuteCommandTool._error(
                "local_process_exit_nonzero",
                ToolErrorCategory.LOCAL_EXECUTION,
                "Local process exited with a nonzero status",
            )
        if (
            action is LocalExecutionAction.KILL
            and observation.status is LocalProcessStatus.KILLED
            and observation.reason_code == "agent_requested"
        ):
            return ToolStatus.SUCCESS, None
        if observation.status is LocalProcessStatus.TIMEOUT:
            return LocalExecuteCommandTool._error(
                "local_process_timeout",
                ToolErrorCategory.TIMEOUT,
                "Local process exceeded its global timeout",
            )
        if observation.status is LocalProcessStatus.CANCELLED:
            error = ToolErrorInfo(
                "local_process_cancelled",
                ToolErrorCategory.CANCELLED,
                "Local process was cancelled with its Run",
                failed_precondition="run_cancelled",
                repair_owner="none",
                retry_policy="never",
                required_change="Start a new run only if the user still wants the action.",
            )
            return ToolStatus.CANCELLED, error
        code = observation.reason_code or "local_process_failed"
        return LocalExecuteCommandTool._error(
            code,
            ToolErrorCategory.LOCAL_EXECUTION,
            "Local process operation failed",
        )

    @staticmethod
    def _error(
        code: str, category: ToolErrorCategory, message: str
    ) -> tuple[ToolStatus, ToolErrorInfo]:
        return ToolStatus.FAILED, ToolErrorInfo(
            code, category, message,
            failed_precondition=code,
            repair_owner="model",
            retry_policy="after_fact_change",
            required_change="Observe a changed process or environment fact before retrying.",
        )

    @staticmethod
    def _failed(
        code: str, category: ToolErrorCategory, message: str
    ) -> ToolHandlerOutput:
        status, error = LocalExecuteCommandTool._error(code, category, message)
        output = LocalExecuteOutput(status="error", stderr=message, reason_code=code)
        return ToolHandlerOutput(
            data=output.model_dump(mode="json"),
            model_text=message,
            status=status,
            error=error,
        )

    @staticmethod
    def _raw_output(output: LocalExecuteOutput) -> str:
        parts = [output.stdout] if output.stdout else []
        if output.stderr:
            parts.append(f"[stderr]\n{output.stderr}")
        return "\n".join(parts)

    @staticmethod
    def _format_model_text(output: LocalExecuteOutput) -> str:
        if output.status == "running":
            return (
                f"Command is still running (process_id={output.process_id}, "
                f"elapsed={output.elapsed_ms}ms). Output so far:\n{output.stdout[-2000:]}"
            )
        if output.status == "exited":
            return (
                f"Command exited (exit={output.exit_code}, {output.duration_ms}ms)\n"
                f"{output.stdout[-2000:]}{output.stderr[-2000:]}"
            )
        if output.status == "killed":
            return f"Command was killed ({output.reason_code}, process_id={output.process_id})"
        if output.status == "timeout":
            return f"Command timed out (process_id={output.process_id})"
        if output.status == "cancelled":
            return f"Command was cancelled with its Run (process_id={output.process_id})"
        return f"Command error: {output.stderr[-2000:]}"


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    if dependencies.local_execution is None:
        raise ValueError("local execution is not configured")
    return LocalExecuteCommandTool(dependencies.local_execution)
