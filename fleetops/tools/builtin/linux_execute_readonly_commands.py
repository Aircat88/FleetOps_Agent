"""Governed execution of model-generated read-only Linux argv plans."""

from __future__ import annotations

import asyncio
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from fleetops.application.ports.policy import CapabilityProtocol
from fleetops.application.ports.remote_access import (
    RemoteAccess,
    RemoteAccessError,
    RemoteCommand,
)
from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.types import (
    TargetResult,
    ToolConvergenceGroup,
    ToolDefinition,
    ToolDirective,
    ToolErrorCategory,
    ToolErrorInfo,
    ToolExecutionContext,
    ToolHandlerOutcome,
    ToolHandlerOutput,
    ToolRisk,
    ToolEffectKind,
    ToolProgressKind,
    ToolStatus,
    ToolTargetKind,
)

TOOL_NAME = "linux_execute_readonly_commands"
TOOL_DESCRIPTION = (
    "Execute model-generated, read-only diagnostic commands on exact trusted host target "
    "IDs already obtained from fleetops_get_environment_context. Supply a structured "
    "commands plan whose commands use argv arrays, never shell strings; commands may differ "
    "by target. The Tool validates every target and command, executes through governed SSH, "
    "and returns exit status, stdout, stderr and duration for the next reasoning step. Shell "
    "expansion does not occur: pathname arguments containing *, ?, [] or {} are rejected "
    "instead of being expanded. To enumerate dynamic paths, use a read-only program such "
    "as find with non-mutating predicates so that the program interprets its own pattern; "
    "never wrap commands in sh or bash. Shell operators, interpreters, privilege escalation, "
    "file writes, process or service control, "
    "package management, external network access and secret paths are forbidden. If exact "
    "target IDs are unknown, call fleetops_get_environment_context first. Wait for this Tool "
    "result to enter history before deciding whether to investigate further or answer."
)

class ReadOnlyCommandSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    command_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    purpose: str = Field(min_length=1, max_length=500)
    target_ids: tuple[str, ...] = Field(min_length=1, max_length=32)
    argv: tuple[str, ...] = Field(
        min_length=1,
        max_length=32,
        description=(
            "Direct-exec argv. Shell pathname expansion is unavailable; pass concrete paths "
            "or use a read-only program's explicit pattern option."
        ),
    )
    timeout_seconds: float = Field(default=10.0, ge=1.0, le=30.0)

    @field_validator("target_ids")
    @classmethod
    def unique_targets(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("command target_ids must be unique")
        return value

class ExecuteReadOnlyCommandsInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    target_ids: tuple[str, ...] = Field(min_length=1, max_length=32)
    commands: tuple[ReadOnlyCommandSpec, ...] = Field(min_length=1, max_length=24)

    @model_validator(mode="after")
    def validate_plan(self) -> ExecuteReadOnlyCommandsInput:
        if len(set(self.target_ids)) != len(self.target_ids):
            raise ValueError("target_ids must be unique")
        command_ids = tuple(item.command_id for item in self.commands)
        if len(set(command_ids)) != len(command_ids):
            raise ValueError("command_id values must be unique")
        referenced = {target for command in self.commands for target in command.target_ids}
        if referenced != set(self.target_ids):
            raise ValueError("target_ids must exactly match command target references")
        return self


class ReadOnlyCommandResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    target_id: str
    command_id: str
    purpose: str
    argv: tuple[str, ...]
    status: Literal["completed", "failed"]
    exit_status: int | None = None
    stdout: str = ""
    stderr: str = ""
    duration_ms: int = Field(ge=0)
    error_code: str | None = None
    stdout_truncated: bool = False
    stderr_truncated: bool = False


class ExecuteReadOnlyCommandsOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    results: tuple[ReadOnlyCommandResult, ...]


class ExecuteReadOnlyCommandsTool(FleetOpsTool):
    name = TOOL_NAME
    description = TOOL_DESCRIPTION
    input_model = ExecuteReadOnlyCommandsInput
    output_model = ExecuteReadOnlyCommandsOutput

    def __init__(self, remote: RemoteAccess) -> None:
        self._remote = remote

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name,
            description=self.description,
            input_model=self.input_model,
            output_model=self.output_model,
            read_only=True,
            concurrency_safe=True,
            exclusive=False,
            idempotent=True,
            risk=ToolRisk.MEDIUM,
            timeout_seconds=35.0,
            effect_kind=ToolEffectKind.READ,
            progress_kind=ToolProgressKind.INVESTIGATION,
            convergence_group=ToolConvergenceGroup.REMOTE_EXECUTION,
            protocol=CapabilityProtocol.SHELL_ARGV,
            target_kind=ToolTargetKind.HOST_SET,
            allowed_directives=frozenset({ToolDirective.CONTINUE_REASONING}),
        )

    async def execute(
        self,
        request: BaseModel,
        context: ToolExecutionContext,
    ) -> ToolHandlerOutcome:
        assert isinstance(request, ExecuteReadOnlyCommandsInput)
        if set(request.target_ids) != set(context.target_ids):
            raise ValueError("resolved targets do not match command plan")
        jobs = tuple(
            (command, target_id)
            for command in request.commands
            for target_id in command.target_ids
        )
        results = tuple(
            await asyncio.gather(
                *(self._execute_one(command, target_id) for command, target_id in jobs)
            )
        )
        target_results = tuple(
            self._target_result(target_id, results) for target_id in request.target_ids
        )
        output = ExecuteReadOnlyCommandsOutput(results=results)
        failures = sum(item.status == "failed" for item in results)
        return ToolHandlerOutcome(
            output=ToolHandlerOutput(
                data=output.model_dump(mode="json"),
                model_text=(
                    f"Completed {len(results) - failures} of {len(results)} governed "
                    "read-only command executions."
                ),
                raw_output=json.dumps(output.model_dump(mode="json"), ensure_ascii=False),
                target_results=target_results,
            ),
            directive=ToolDirective.CONTINUE_REASONING,
        )

    async def _execute_one(
        self,
        command: ReadOnlyCommandSpec,
        target_id: str,
    ) -> ReadOnlyCommandResult:
        try:
            result = await self._remote.run(
                target_id,
                RemoteCommand(command_id=command.command_id, argv=command.argv),
                timeout_seconds=command.timeout_seconds,
            )
        except RemoteAccessError as exc:
            return ReadOnlyCommandResult(
                target_id=target_id,
                command_id=command.command_id,
                purpose=command.purpose,
                argv=command.argv,
                status="failed",
                duration_ms=0,
                error_code=exc.code,
            )
        stdout, stdout_truncated = _bounded_output(result.stdout)
        stderr, stderr_truncated = _bounded_output(result.stderr)
        return ReadOnlyCommandResult(
            target_id=target_id,
            command_id=command.command_id,
            purpose=command.purpose,
            argv=command.argv,
            status="completed",
            exit_status=result.exit_status,
            stdout=stdout,
            stderr=stderr,
            duration_ms=result.duration_ms,
            stdout_truncated=stdout_truncated,
            stderr_truncated=stderr_truncated,
        )

    @staticmethod
    def _target_result(
        target_id: str,
        results: tuple[ReadOnlyCommandResult, ...],
    ) -> TargetResult:
        selected = tuple(item for item in results if item.target_id == target_id)
        failures = tuple(item for item in selected if item.status == "failed")
        data = {"command_count": len(selected), "failed_count": len(failures)}
        if not failures:
            return TargetResult(target_id, ToolStatus.SUCCESS, data)
        if len(failures) < len(selected):
            return TargetResult(
                target_id,
                ToolStatus.PARTIAL,
                data,
                ToolErrorInfo(
                    "partial_commands",
                    ToolErrorCategory.TRANSPORT,
                    "Some commands could not be executed",
                    False,
                ),
            )
        return TargetResult(
            target_id,
            ToolStatus.FAILED,
            data,
            ToolErrorInfo(
                "all_commands_failed",
                ToolErrorCategory.TRANSPORT,
                "Commands could not be executed on this target",
                False,
            ),
        )


def _bounded_output(value: str, limit: int = 32_000) -> tuple[str, bool]:
    if len(value) <= limit:
        return value, False
    return value[:limit], True


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    return ExecuteReadOnlyCommandsTool(dependencies.remote_access)
