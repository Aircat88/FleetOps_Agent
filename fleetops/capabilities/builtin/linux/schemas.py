"""Pydantic schemas for the Linux read-only capabilities."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from fleetops.capabilities.builtin.linux.command_policy import (
    validate_readonly_argv,
)


class TargetedInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    target_ids: tuple[str, ...] = Field(
        min_length=1,
        max_length=32,
        description=(
            "Exact host IDs returned by Inventory; never use IP addresses or "
            "invented host names"
        ),
    )


class ServiceInput(TargetedInput):
    service_id: str = Field(
        min_length=1,
        max_length=128,
        description="Exact service ID returned by Inventory",
    )


class RecentLogsInput(ServiceInput):
    lines: int = Field(
        default=100,
        ge=1,
        le=500,
        description="Number of most recent managed log lines to read per host",
    )


class ConnectivityInput(TargetedInput):
    destination_service_id: str = Field(
        min_length=1,
        max_length=128,
        description="Exact destination service ID returned by Inventory",
    )


class ReadOnlyCommandSpec(BaseModel):
    """One model-generated command, expressed without a shell command string."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    command_id: str = Field(
        pattern=r"^[a-z][a-z0-9_-]{0,63}$",
        description="Unique command identifier using lowercase letters, numbers and underscores",
    )
    purpose: str = Field(
        min_length=1,
        max_length=500,
        description="Why this read-only diagnostic command is necessary",
    )
    target_ids: tuple[str, ...] = Field(
        min_length=1,
        max_length=32,
        description="Exact host IDs returned by Inventory on which to run this command",
    )
    argv: tuple[str, ...] = Field(
        min_length=1,
        max_length=32,
        description=(
            "Command as an argv array, never a shell string. Do not use shell operators, "
            "interpreters, privilege escalation, file modification, process control, "
            "package management, external network access, or protected secret paths."
        ),
    )
    timeout_seconds: float = Field(
        default=10.0,
        ge=1.0,
        le=30.0,
        description="Per-host execution timeout for this command",
    )

    @field_validator("target_ids")
    @classmethod
    def validate_target_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("command target_ids must be unique")
        return value

    @field_validator("argv")
    @classmethod
    def validate_argv(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return validate_readonly_argv(value)


class ExecuteReadOnlyCommandsInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    target_ids: tuple[str, ...] = Field(
        min_length=1,
        max_length=32,
        description=(
            "Union of exact Inventory host IDs referenced by commands; this set is "
            "validated by the governance gateway"
        ),
    )
    commands: tuple[ReadOnlyCommandSpec, ...] = Field(
        min_length=1,
        max_length=24,
        description=(
            "Read-only diagnostic command plan. Commands may differ by target. "
            "First query Inventory when host IDs or platform facts are unknown."
        ),
    )

    @model_validator(mode="after")
    def validate_plan(self) -> "ExecuteReadOnlyCommandsInput":
        if len(set(self.target_ids)) != len(self.target_ids):
            raise ValueError("target_ids must be unique")
        command_ids = tuple(item.command_id for item in self.commands)
        if len(set(command_ids)) != len(command_ids):
            raise ValueError("command_id values must be unique within one plan")
        referenced = tuple(
            dict.fromkeys(
                target_id
                for command in self.commands
                for target_id in command.target_ids
            )
        )
        if set(referenced) != set(self.target_ids):
            raise ValueError("target_ids must exactly match command target references")
        return self


class HostSnapshot(BaseModel):
    host_id: str
    load_1m: float
    memory_total_kb: int
    memory_available_kb: int
    root_total_kb: int
    root_available_kb: int
    uptime_seconds: float


class HostSnapshotOutput(BaseModel):
    results: tuple[HostSnapshot, ...]


class ReadOnlyCommandResult(BaseModel):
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
    results: tuple[ReadOnlyCommandResult, ...]


class ServiceStatus(BaseModel):
    host_id: str
    service_id: str
    running: bool
    matching_processes: tuple[str, ...]
    probe_kind: str = "process"


class ServiceStatusOutput(BaseModel):
    results: tuple[ServiceStatus, ...]


class LogTail(BaseModel):
    host_id: str
    service_id: str
    content: str
    lines_requested: int


class RecentLogsOutput(BaseModel):
    results: tuple[LogTail, ...]


class PortStatus(BaseModel):
    host_id: str
    service_id: str
    port: int
    listening: bool


class PortStatusOutput(BaseModel):
    results: tuple[PortStatus, ...]


class ConnectivityStatus(BaseModel):
    source_host_id: str
    destination_host_id: str
    destination_service_id: str
    port: int
    reachable: bool


class ConnectivityOutput(BaseModel):
    results: tuple[ConnectivityStatus, ...]


class ConfigSummary(BaseModel):
    host_id: str
    service_id: str
    path: str
    sha256: str = Field(min_length=64, max_length=64)
    values: dict[str, str]


class ConfigSummaryOutput(BaseModel):
    results: tuple[ConfigSummary, ...]


class ConfigComparisonOutput(BaseModel):
    service_id: str
    consistent: bool
    digests_by_host: dict[str, str]
