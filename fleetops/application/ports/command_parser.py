"""Protocol-neutral command parsing contracts."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class ShellDialect(StrEnum):
    BASH = "bash"


class CommandParseError(ValueError):
    def __init__(self, code: str, safe_message: str) -> None:
        self.code = code
        self.safe_message = safe_message
        super().__init__(safe_message)


@dataclass(frozen=True, slots=True)
class CommandSegment:
    executable: str
    arguments: tuple[str, ...]
    canonical_text: str

    def __post_init__(self) -> None:
        if not self.executable or not self.canonical_text:
            raise ValueError("command segment must not be empty")


@dataclass(frozen=True, slots=True)
class CommandRedirect:
    operator: str
    destination: str

    def __post_init__(self) -> None:
        if not self.operator or not self.destination:
            raise ValueError("command redirect must not be empty")


@dataclass(frozen=True, slots=True)
class ParsedCommand:
    command_text: str
    shell_dialect: ShellDialect
    segments: tuple[CommandSegment, ...]
    operators: tuple[str, ...]
    redirects: tuple[CommandRedirect, ...]
    path_scope: tuple[str, ...]
    permission_patterns: tuple[str, ...]
    parser_id: str
    parser_version: str

    def __post_init__(self) -> None:
        if not self.command_text.strip() or not self.segments:
            raise ValueError("parsed command must contain a command segment")
        if not self.parser_id or not self.parser_version:
            raise ValueError("parser identity must not be empty")


class CommandParser(Protocol):
    @property
    def parser_id(self) -> str: ...

    @property
    def version(self) -> str: ...

    def parse(self, command_text: str, dialect: ShellDialect) -> ParsedCommand: ...
