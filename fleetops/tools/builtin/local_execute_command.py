"""Governed local command execution tool with async polling support."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field
from typing import Literal

from fleetops.application.ports.policy import CapabilityProtocol
from fleetops.application.services.deny_patterns import DenyPatternMatcher
from fleetops.application.services.workspace_guard import (
    resolve_workspace_working_directory,
)
from fleetops.infrastructure.local.process_executor import (
    LocalProcessExecutor,
    ProcessObservation,
    ProcessStatus,
)
from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.types import (
    TargetResult,
    ToolDefinition,
    ToolDirective,
    ToolErrorCategory,
    ToolErrorInfo,
    ToolExecutionContext,
    ToolHandlerOutcome,
    ToolHandlerOutput,
    ToolRisk,
    ToolStatus,
    ToolTargetKind,
)

OBSERVE_WINDOW_MS = 8000
TOOL_NAME = "local_execute_command"
TOOL_DESCRIPTION = (
    "Execute a command on the local Windows machine using PowerShell or cmd. "
    "First call starts a new subprocess; subsequent calls with the same pid "
    "continue observing output. If the command is still running after the "
    "observation window, the tool returns status=running with partial output. "
    "The Agent should observe the output and decide whether to continue polling "
    "or kill the process. Commands that write outside the workspace trigger "
    "approval. Dangerous commands (shutdown, format, diskpart, etc.) are "
    "blocked entirely."
)


class LocalExecuteInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    command_text: str = Field(default="", max_length=4096)
    working_directory: str | None = None
    pid: int | None = Field(default=None, description="Pass pid to observe a running process")
    action: Literal["start", "observe", "kill"] | None = None
    shell_dialect: Literal["powershell", "cmd"] = "powershell"


class LocalExecuteOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["completed", "running", "killed", "timeout", "error"]
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    pid: int | None = None
    elapsed_ms: int = 0
    duration_ms: int = 0
    reason: str | None = None


class LocalExecuteCommandTool(FleetOpsTool):
    def __init__(self, executor: LocalProcessExecutor, deny_matcher: DenyPatternMatcher) -> None:
        self._executor = executor
        self._deny_matcher = deny_matcher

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
            protocol=CapabilityProtocol.LOCAL_SHELL,
            target_kind=ToolTargetKind.NONE,
            allowed_directives=frozenset({ToolDirective.CONTINUE_REASONING}),
            max_attempts=1,
        )

    async def execute(
        self,
        validated_input: BaseModel,
        context: ToolExecutionContext,
    ) -> ToolHandlerOutcome:
        input_data: LocalExecuteInput = validated_input  # type: ignore[assignment]
        workspace_root = context.workspace_root or ""
        owner_key = f"{context.actor_id}:{context.session_id or context.run_id}"
        action = input_data.action or ("observe" if input_data.pid is not None else "start")

        if action in {"observe", "kill"}:
            if input_data.pid is None:
                return self._input_error("A pid is required to observe or kill a process")
            if action == "kill":
                obs = await self._executor.kill(input_data.pid, owner_key=owner_key)
            else:
                obs = await self._executor.observe(
                    input_data.pid,
                    max_wait_ms=OBSERVE_WINDOW_MS,
                    owner_key=owner_key,
                )
            output = self._map_observation(obs)
            return ToolHandlerOutcome(
                ToolHandlerOutput(
                    data=output.model_dump(mode="json"),
                    model_text=self._format_model_text(output),
                    raw_output=self._raw_output(output),
                ),
                ToolDirective.CONTINUE_REASONING,
            )
        if input_data.pid is not None:
            return self._input_error("A pid cannot be supplied when starting a process")
        if not input_data.command_text.strip():
            return self._input_error("command_text is required when starting a process")

        # First call: check deny patterns
        denied = self._deny_matcher.check(input_data.command_text)
        if denied is not None:
            error = ToolErrorInfo(
                "dangerous_command_blocked",
                ToolErrorCategory.PERMISSION,
                f"Command blocked by safety policy: {denied[1]}",
            )
            output = LocalExecuteOutput(
                status="error",
                stderr=error.safe_message,
            )
            return ToolHandlerOutcome(
                ToolHandlerOutput(
                    data=output.model_dump(mode="json"),
                    model_text=error.safe_message,
                ),
                ToolDirective.CONTINUE_REASONING,
            )

        requested_working_directory = input_data.working_directory or workspace_root
        if not requested_working_directory:
            return self._input_error("A workspace or working_directory is required")
        working_directory = (
            resolve_workspace_working_directory(
                requested_working_directory, workspace_root
            )
            if workspace_root
            else requested_working_directory
        )
        proc = await self._executor.start(
            input_data.command_text,
            working_directory,
            input_data.shell_dialect,
            owner_key=owner_key,
        )
        obs = await self._executor.observe(
            proc.pid,
            max_wait_ms=OBSERVE_WINDOW_MS,
            owner_key=owner_key,
        )
        output = self._map_observation(obs)
        return ToolHandlerOutcome(
            ToolHandlerOutput(
                data=output.model_dump(mode="json"),
                model_text=self._format_model_text(output),
                raw_output=self._raw_output(output),
            ),
            ToolDirective.CONTINUE_REASONING,
        )

    @staticmethod
    def _map_observation(obs: ProcessObservation) -> LocalExecuteOutput:
        status_map = {
            ProcessStatus.COMPLETED: "completed",
            ProcessStatus.RUNNING: "running",
            ProcessStatus.KILLED: "killed",
            ProcessStatus.TIMEOUT: "timeout",
            ProcessStatus.ERROR: "error",
        }
        return LocalExecuteOutput(
            status=status_map.get(obs.status, "error"),
            exit_code=obs.exit_code,
            stdout=obs.stdout,
            stderr=obs.stderr,
            pid=obs.pid,
            elapsed_ms=obs.elapsed_ms,
            duration_ms=obs.duration_ms,
            reason=obs.killed_by,
        )

    @staticmethod
    def _input_error(message: str) -> ToolHandlerOutcome:
        output = LocalExecuteOutput(status="error", stderr=message)
        return ToolHandlerOutcome(
            ToolHandlerOutput(
                data=output.model_dump(mode="json"),
                model_text=message,
            ),
            ToolDirective.CONTINUE_REASONING,
        )

    @staticmethod
    def _raw_output(output: LocalExecuteOutput) -> str:
        parts = []
        if output.stdout:
            parts.append(output.stdout)
        if output.stderr:
            parts.append(f"[stderr]\n{output.stderr}")
        return "\n".join(parts)

    @staticmethod
    def _format_model_text(output: LocalExecuteOutput) -> str:
        if output.status == "running":
            return (
                f"Command is still running (pid={output.pid}, "
                f"elapsed={output.elapsed_ms}ms). "
                f"Output so far:\n{output.stdout[-2000:]}"
            )
        if output.status == "completed":
            return f"Command completed (exit={output.exit_code}, {output.duration_ms}ms)\n{output.stdout[-2000:]}"
        if output.status == "killed":
            return f"Command was killed ({output.reason or 'requested'}, pid={output.pid})\n{output.stdout[-2000:]}"
        if output.status == "timeout":
            return f"Command timed out (pid={output.pid})\n{output.stdout[-2000:]}"
        return f"Command error: {output.stderr[-2000:]}"


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    if dependencies.local_executor is None:
        raise ValueError("local executor is not configured")
    return LocalExecuteCommandTool(
        executor=dependencies.local_executor,
        deny_matcher=dependencies.local_deny_matcher or DenyPatternMatcher.empty(),
    )
