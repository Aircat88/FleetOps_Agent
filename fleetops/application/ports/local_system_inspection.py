"""Structured, read-only inspection of the machine running FleetOps."""

from __future__ import annotations

from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict


class PythonEnvironmentInfo(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    interpreter_path: str
    version: str | None
    implementation: Literal["cpython", "pypy", "ironpython", "unknown"]
    architecture: str | None
    environment_kind: Literal[
        "system", "venv", "virtualenv", "conda", "pyenv", "workspace", "unknown"
    ]
    environment_root: str | None
    is_active: bool
    discovered_by: tuple[
        Literal["current_process", "path", "py_launcher", "conda", "workspace"], ...
    ]
    confidence: Literal["confirmed", "reported", "candidate"]
    warnings: tuple[str, ...] = ()


class LocalSystemInspectionResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    platform: str
    environments: tuple[PythonEnvironmentInfo, ...]
    discovery_methods: tuple[str, ...]
    incomplete: bool = False
    warnings: tuple[str, ...] = ()


class LocalSystemInspectionPort(Protocol):
    async def inspect_python_environments(
        self,
        *,
        workspace_root: Path | None,
        include_workspace: bool,
        include_conda: bool,
        timeout_seconds: float,
    ) -> LocalSystemInspectionResult: ...
