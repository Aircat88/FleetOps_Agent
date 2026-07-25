"""Governed execution of model-generated read-only Linux argv plans."""

from __future__ import annotations

import asyncio
import json
from pathlib import PurePosixPath
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_core import PydanticCustomError

from fleetops.application.ports.remote_access import (
    RemoteAccess,
    RemoteAccessError,
    RemoteCommand,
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

TOOL_NAME = "linux_execute_readonly_commands"
TOOL_DESCRIPTION = (
    "Execute model-generated, read-only diagnostic commands on exact trusted host target "
    "IDs already obtained from fleetops_get_environment_context. Supply a structured "
    "commands plan whose commands use argv arrays, never shell strings; commands may differ "
    "by target. The Tool validates every target and command, executes through governed SSH, "
    "and returns exit status, stdout, stderr and duration for the next reasoning step. Shell "
    "operators, interpreters, privilege escalation, file writes, process or service control, "
    "package management, external network access and secret paths are forbidden. If exact "
    "target IDs are unknown, call fleetops_get_environment_context first. Wait for this Tool "
    "result to enter history before deciding whether to investigate further or answer."
)

_EXECUTABLE_PATTERN = re.compile(
    r"^(?:/(?:usr/)?(?:s?bin)/)?[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$"
)
_BLOCKED_EXECUTABLES = frozenset(
    {
        "apk", "apt", "apt-get", "ash", "awk", "bash", "busybox", "chattr",
        "chgrp", "chmod", "chown", "cp", "curl", "dash", "dd", "dnf",
        "docker", "env", "eval", "fdisk", "git", "halt", "install", "iptables",
        "kill", "killall", "kubectl", "ln", "login", "make", "mkfs", "mkdir",
        "mount", "mv", "nc", "netcat", "nft", "nice", "node", "nohup", "npm",
        "nsenter", "passwd", "perl", "pip", "pip3", "pkill", "poweroff", "python",
        "python3", "reboot", "rm", "rmdir", "rpm", "rsync", "ruby", "scp", "sed",
        "service", "sftp", "sh", "shutdown", "socat", "ssh", "su", "sudo",
        "systemctl", "tar", "tee", "telnet", "timeout", "touch", "truncate",
        "umount", "unshare", "useradd", "userdel", "usermod", "vi", "vim", "wget",
        "xargs", "yum", "zsh",
    }
)
_SHELL_META = re.compile(r"(?:\$\(|`|\n|\r|\x00)")
_SENSITIVE_PATH = re.compile(
    r"(?:^|/)(?:\.ssh|\.env|shadow|gshadow|sudoers)(?:$|/)|"
    r"^/(?:root|run/secrets|var/run/secrets)(?:$|/)|"
    r"^/proc/(?:self|\d+)/(?:environ|mem)(?:$|/)",
    re.IGNORECASE,
)
_SHELL_OPERATORS = frozenset({";", "&&", "||", "|", "&", ">", ">>", "<", "<<"})


def validate_readonly_argv(argv: tuple[str, ...]) -> tuple[str, ...]:
    def deny(message: str) -> None:
        raise PydanticCustomError("policy_denied", message)

    if not argv or len(argv) > 32 or any(not item or len(item) > 2048 for item in argv):
        deny("command argv must be non-empty and bounded")
    if any(_SHELL_META.search(item) for item in argv) or any(item in _SHELL_OPERATORS for item in argv):
        deny("shell control syntax is forbidden")
    executable = argv[0]
    if not _EXECUTABLE_PATTERN.fullmatch(executable):
        deny("command executable is not an allowed binary form")
    executable_name = PurePosixPath(executable).name.lower()
    if executable_name in _BLOCKED_EXECUTABLES:
        deny("command executable is blocked")
    lowered = tuple(item.lower() for item in argv[1:])
    if executable_name == "find" and any(item in {"-delete", "-exec", "-execdir", "-ok", "-okdir"} for item in lowered):
        deny("find mutation and execution actions are forbidden")
    if executable_name == "sysctl" and ("-w" in lowered or any("=" in item for item in lowered)):
        deny("sysctl writes are forbidden")
    if executable_name == "ip" and any(item in {"add", "append", "change", "delete", "del", "flush", "replace", "set"} for item in lowered):
        deny("network configuration changes are forbidden")
    if any(_SENSITIVE_PATH.search(item) for item in argv[1:]):
        deny("protected paths are forbidden")
    return argv


class ReadOnlyCommandSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    command_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    purpose: str = Field(min_length=1, max_length=500)
    target_ids: tuple[str, ...] = Field(min_length=1, max_length=32)
    argv: tuple[str, ...] = Field(min_length=1, max_length=32)
    timeout_seconds: float = Field(default=10.0, ge=1.0, le=30.0)

    @field_validator("target_ids")
    @classmethod
    def unique_targets(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("command target_ids must be unique")
        return value

    @field_validator("argv")
    @classmethod
    def readonly_argv(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return validate_readonly_argv(value)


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
