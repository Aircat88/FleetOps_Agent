"""Asynchronous local subprocess executor with start / observe / kill lifecycle."""
from __future__ import annotations
import asyncio
import os
import signal
import subprocess
import time
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal
_DEFAULT_OBSERVE_WINDOW_MS = 8000
_DEFAULT_GLOBAL_TIMEOUT_MS = 300_000
_KILL_GRACE_MS = 1000
class ProcessStatus(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    KILLED = "killed"
    TIMEOUT = "timeout"
    ERROR = "error"
@dataclass(frozen=True, slots=True)
class RunningProcess:
    pid: int
    started_at_ms: int
    command_text: str
    cwd: str
    dialect: str
@dataclass(frozen=True, slots=True)
class ProcessObservation:
    status: ProcessStatus
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    pid: int | None = None
    elapsed_ms: int = 0
    duration_ms: int = 0
    killed_by: str | None = None
@dataclass
class _ManagedProcess:
    process: asyncio.subprocess.Process
    info: RunningProcess
    stdout_chunks: list[str] = field(default_factory=list)
    stderr_chunks: list[str] = field(default_factory=list)
    stdout_done: bool = False
    stderr_done: bool = False
    killed: bool = False
