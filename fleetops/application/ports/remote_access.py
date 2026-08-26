"""Controlled remote-command transport boundary."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePosixPath
import shlex
from typing import Protocol

from fleetops.domain.machine import CredentialRef
from fleetops.application.managed_host_contracts import HostKeyFingerprint


@dataclass(frozen=True, slots=True)
class MachineConnectionSpec:
    machine_id: str
    address: str
    port: int
    username: str
    credential_ref: CredentialRef
    config_revision: int
    connect_timeout_seconds: float
    command_timeout_seconds: float
    working_directory: str
    host_key: HostKeyFingerprint | None = None


@dataclass(frozen=True, slots=True)
class RemoteFileResult:
    machine_id: str
    remote_path: str
    byte_count: int
    sha256: str
    dispatch_status: "DispatchStatus"
    effect_status: "EffectStatus"
    content: bytes | None = None
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class RemoteFileEntry:
    path: str
    is_directory: bool
    byte_count: int | None


@dataclass(frozen=True, slots=True)
class RemoteCommand:
    command_id: str
    argv: tuple[str, ...]
    working_directory: str | None = None

    def __post_init__(self) -> None:
        if not self.command_id or not self.argv or not self.argv[0]:
            raise ValueError("remote command ID and argv must not be empty")
        if any("\x00" in argument or "\n" in argument or "\r" in argument for argument in self.argv):
            raise ValueError("remote command arguments contain control characters")
        if self.working_directory is not None:
            directory = PurePosixPath(self.working_directory)
            if (
                not self.working_directory
                or not directory.is_absolute()
                or ".." in directory.parts
                or "\x00" in self.working_directory
            ):
                raise ValueError("remote command working directory must be an absolute POSIX path")

    def render(self) -> str:
        command = shlex.join(self.argv)
        if self.working_directory is None:
            return command
        script = f"cd -- {shlex.quote(self.working_directory)} && {command}"
        return f"bash --noprofile --norc -c {shlex.quote(script)}"


@dataclass(frozen=True, slots=True)
class RemoteCommandResult:
    host_id: str
    command_id: str
    exit_status: int
    stdout: str
    stderr: str
    duration_ms: int


class DispatchStatus(StrEnum):
    NOT_STARTED = "not_started"
    STARTED = "started"
    ACKNOWLEDGED = "acknowledged"
    UNKNOWN = "unknown"


class EffectStatus(StrEnum):
    NOT_OBSERVED = "not_observed"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class ControlledShellCommand:
    command_id: str
    command_text: str
    shell_dialect: str
    working_directory: str

    def __post_init__(self) -> None:
        if not all(
            value.strip()
            for value in (
                self.command_id,
                self.command_text,
                self.shell_dialect,
                self.working_directory,
            )
        ):
            raise ValueError("controlled Shell command fields must not be blank")
        if "\x00" in self.command_text or "\x00" in self.working_directory:
            raise ValueError("controlled Shell command contains a null byte")
        if self.shell_dialect != "bash":
            raise ValueError("unsupported controlled Shell dialect")
        if not self.working_directory.startswith("/"):
            raise ValueError("controlled Shell working directory must be absolute")

    def render(self) -> str:
        script = f"cd -- {shlex.quote(self.working_directory)} && {self.command_text}"
        return f"bash --noprofile --norc -c {shlex.quote(script)}"


@dataclass(frozen=True, slots=True)
class ControlledShellResult:
    host_id: str
    command_id: str
    dispatch_status: DispatchStatus
    effect_status: EffectStatus
    exit_status: int | None
    stdout: str
    stderr: str
    duration_ms: int
    error_code: str | None = None


class RemoteAccessError(Exception):
    def __init__(
        self,
        code: str,
        safe_message: str,
        *,
        retryable: bool,
        dispatch_status: DispatchStatus = DispatchStatus.NOT_STARTED,
        effect_status: EffectStatus = EffectStatus.NOT_OBSERVED,
    ) -> None:
        self.code = code
        self.safe_message = safe_message
        self.retryable = retryable
        self.dispatch_status = dispatch_status
        self.effect_status = effect_status
        super().__init__(safe_message)


class RemoteAccess(Protocol):
    async def run(
        self,
        host_id: str,
        command: RemoteCommand,
        *,
        timeout_seconds: float | None = None,
    ) -> RemoteCommandResult: ...

    async def run_shell(
        self,
        host_id: str,
        command: ControlledShellCommand,
        *,
        timeout_seconds: float,
    ) -> ControlledShellResult: ...

    async def list_files(
        self, host_id: str, root_path: str, pattern: str, *, limit: int
    ) -> tuple[RemoteFileEntry, ...]: ...

    async def read_file(
        self, host_id: str, root_path: str, remote_path: str, *, byte_limit: int
    ) -> RemoteFileResult: ...

    async def write_file(
        self,
        host_id: str,
        root_path: str,
        remote_path: str,
        content: bytes,
        *,
        expected_hash: str | None,
        require_absent: bool,
    ) -> RemoteFileResult: ...

    async def delete_file(
        self, host_id: str, root_path: str, remote_path: str, *, expected_hash: str
    ) -> RemoteFileResult: ...

    async def connection_spec(self, host_id: str) -> MachineConnectionSpec: ...
