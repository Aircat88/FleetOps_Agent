"""Controlled remote-command transport boundary."""

from __future__ import annotations

from dataclasses import dataclass
import shlex
from typing import Protocol


@dataclass(frozen=True, slots=True)
class RemoteCommand:
    command_id: str
    argv: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.command_id or not self.argv or not self.argv[0]:
            raise ValueError("remote command ID and argv must not be empty")
        if any("\x00" in argument or "\n" in argument or "\r" in argument for argument in self.argv):
            raise ValueError("remote command arguments contain control characters")

    def render(self) -> str:
        return shlex.join(self.argv)


@dataclass(frozen=True, slots=True)
class RemoteCommandResult:
    host_id: str
    command_id: str
    exit_status: int
    stdout: str
    stderr: str
    duration_ms: int


class RemoteAccessError(Exception):
    def __init__(self, code: str, safe_message: str, *, retryable: bool) -> None:
        self.code = code
        self.safe_message = safe_message
        self.retryable = retryable
        super().__init__(safe_message)


class RemoteAccess(Protocol):
    async def run(
        self,
        host_id: str,
        command: RemoteCommand,
        *,
        timeout_seconds: float | None = None,
    ) -> RemoteCommandResult: ...
