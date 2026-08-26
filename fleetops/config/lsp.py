"""Fixed Windows stdio language-server configuration."""

from __future__ import annotations

import shlex
from dataclasses import dataclass

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


@dataclass(frozen=True, slots=True)
class LspServerCommand:
    language: str
    argv: tuple[str, ...]


class LspSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FLEETOPS_LSP_", env_file=".env", env_file_encoding="utf-8", extra="ignore",
    )

    enabled: bool = True
    python_command: str = "pyright-langserver --stdio"
    typescript_command: str = "typescript-language-server --stdio"
    request_timeout_seconds: float = Field(default=12, gt=0, le=60)
    max_source_bytes: int = Field(default=1_000_000, ge=1024, le=5_000_000)
    max_results: int = Field(default=200, ge=1, le=1000)

    def commands(self) -> tuple[LspServerCommand, ...]:
        return (
            LspServerCommand("python", _command(self.python_command)),
            LspServerCommand("typescript", _command(self.typescript_command)),
        )


def _command(value: str) -> tuple[str, ...]:
    argv = tuple(shlex.split(value, posix=False))
    if not argv or not all(item.strip() for item in argv):
        raise ValueError("language-server command must not be blank")
    return argv
