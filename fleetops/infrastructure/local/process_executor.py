"""Asynchronous local subprocess execution with bounded output and hard stops."""

from __future__ import annotations

import asyncio
import hashlib
import os
import signal
import subprocess
import time
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal


_DEFAULT_OBSERVE_WINDOW_MS = 8_000
_DEFAULT_GLOBAL_TIMEOUT_MS = 300_000
_KILL_GRACE_MS = 1_000
_DOOM_POLL_THRESHOLD = 8
_MAX_PENDING_CHARS = 256_000
_MAX_TAIL_CHARS = 1_000_000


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
class _StreamBuffer:
    pending: str = ""
    tail: str = ""
    truncated: bool = False

    def append(self, value: str) -> None:
        self.pending += value
        self.tail = (self.tail + value)[-_MAX_TAIL_CHARS:]
        if len(self.pending) > _MAX_PENDING_CHARS:
            self.pending = self.pending[-_MAX_PENDING_CHARS:]
            self.truncated = True

    def drain(self) -> str:
        value = self.pending
        self.pending = ""
        if self.truncated:
            value = "[earlier output truncated]\n" + value
            self.truncated = False
        return value


@dataclass
class _ManagedProcess:
    process: asyncio.subprocess.Process
    info: RunningProcess
    owner_key: str | None
    stdout: _StreamBuffer = field(default_factory=_StreamBuffer)
    stderr: _StreamBuffer = field(default_factory=_StreamBuffer)
    stdout_task: asyncio.Task[None] | None = None
    stderr_task: asyncio.Task[None] | None = None
    watchdog_task: asyncio.Task[None] | None = None
    terminal_reason: str | None = None
    last_progress_hash: str | None = None
    unchanged_polls: int = 0
    lifecycle_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class LocalProcessExecutor:
    """Manage local subprocess lifecycle for one active process per owner."""

    def __init__(
        self,
        *,
        default_observe_window_ms: int = _DEFAULT_OBSERVE_WINDOW_MS,
        global_timeout_ms: int = _DEFAULT_GLOBAL_TIMEOUT_MS,
    ) -> None:
        if default_observe_window_ms <= 0 or global_timeout_ms <= 0:
            raise ValueError("timeouts must be positive")
        self._default_observe_window_ms = default_observe_window_ms
        self._global_timeout_ms = global_timeout_ms
        self._processes: dict[int, _ManagedProcess] = {}
        self._lock = asyncio.Lock()

    async def start(
        self,
        command_text: str,
        cwd: str,
        dialect: Literal["powershell", "cmd"] = "powershell",
        *,
        owner_key: str | None = None,
    ) -> RunningProcess:
        if not command_text.strip():
            raise ValueError("command_text must not be blank")
        if not cwd or not os.path.isdir(cwd):
            raise ValueError(f"working directory does not exist: {cwd}")
        if dialect == "cmd":
            program = os.environ.get("ComSpec", "cmd.exe")
            args = [program, "/D", "/C", command_text]
        else:
            program = "pwsh.exe"
            args = [program, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", command_text]
        async with self._lock:
            if any(
                item.owner_key == owner_key and item.process.returncode is None
                for item in self._processes.values()
            ):
                raise ValueError("an owner may have only one active local process")
            proc = await asyncio.create_subprocess_exec(
                *args,
                cwd=cwd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                creationflags=(
                    subprocess.CREATE_NEW_PROCESS_GROUP
                    | subprocess.CREATE_NO_WINDOW
                ),
            )
            now_ms = int(time.time() * 1000)
            info = RunningProcess(proc.pid or 0, now_ms, command_text, cwd, dialect)
            managed = _ManagedProcess(proc, info, owner_key)
            managed.stdout_task = asyncio.create_task(
                self._pump(proc.stdout, managed.stdout), name=f"local-stdout-{info.pid}"
            )
            managed.stderr_task = asyncio.create_task(
                self._pump(proc.stderr, managed.stderr), name=f"local-stderr-{info.pid}"
            )
            managed.watchdog_task = asyncio.create_task(
                self._watchdog(managed), name=f"local-timeout-{info.pid}"
            )
            self._processes[info.pid] = managed
            self._discard_old_completed()
        return info

    async def observe(
        self,
        pid: int,
        max_wait_ms: int | None = None,
        *,
        owner_key: str | None = None,
    ) -> ProcessObservation:
        managed = self._owned_process(pid, owner_key)
        if managed is None:
            return self._not_found(pid)
        wait_ms = max_wait_ms or self._default_observe_window_ms
        if wait_ms <= 0:
            raise ValueError("max_wait_ms must be positive")

        async with managed.lifecycle_lock:
            if managed.process.returncode is None:
                try:
                    await asyncio.wait_for(
                        asyncio.shield(managed.process.wait()), wait_ms / 1000.0
                    )
                except asyncio.TimeoutError:
                    pass
            if managed.process.returncode is not None:
                return await self._completed(managed)

            progress_hash = hashlib.sha256(
                (managed.stdout.tail[-512:] + managed.stderr.tail[-512:]).encode("utf-8")
            ).hexdigest()
            if progress_hash == managed.last_progress_hash:
                managed.unchanged_polls += 1
            else:
                managed.last_progress_hash = progress_hash
                managed.unchanged_polls = 1
            if managed.unchanged_polls >= _DOOM_POLL_THRESHOLD:
                return await self._terminate_locked(managed, "doom_loop")
            return self._observation(managed, ProcessStatus.RUNNING)

    async def kill(
        self, pid: int, *, owner_key: str | None = None
    ) -> ProcessObservation:
        managed = self._owned_process(pid, owner_key)
        if managed is None:
            return self._not_found(pid)
        async with managed.lifecycle_lock:
            if managed.process.returncode is not None:
                return await self._completed(managed)
            return await self._terminate_locked(managed, "agent_requested")

    async def cleanup_orphans(self) -> None:
        async with self._lock:
            managed_processes = tuple(self._processes.values())
        for managed in managed_processes:
            if managed.process.returncode is None:
                try:
                    async with managed.lifecycle_lock:
                        await self._terminate_locked(managed, "cleanup")
                except Exception:
                    pass
            self._cancel_task(managed.watchdog_task)
        async with self._lock:
            self._processes.clear()

    async def _watchdog(self, managed: _ManagedProcess) -> None:
        try:
            await asyncio.sleep(self._global_timeout_ms / 1000.0)
            async with managed.lifecycle_lock:
                if managed.process.returncode is None:
                    await self._terminate_locked(managed, "global_timeout")
        except asyncio.CancelledError:
            return

    async def _terminate_locked(
        self, managed: _ManagedProcess, reason: str
    ) -> ProcessObservation:
        managed.terminal_reason = reason
        proc = managed.process
        try:
            proc.send_signal(signal.CTRL_BREAK_EVENT)
            await asyncio.wait_for(proc.wait(), _KILL_GRACE_MS / 1000.0)
        except (asyncio.TimeoutError, OSError):
            if proc.returncode is None:
                await self._force_kill_tree(proc)
        return await self._completed(managed)

    @staticmethod
    async def _force_kill_tree(proc: asyncio.subprocess.Process) -> None:
        try:
            killer = await asyncio.create_subprocess_exec(
                "taskkill.exe",
                "/PID",
                str(proc.pid),
                "/T",
                "/F",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(killer.wait(), timeout=3.0)
        except (FileNotFoundError, asyncio.TimeoutError):
            proc.kill()
        if proc.returncode is None:
            try:
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                proc.kill()

    async def _completed(self, managed: _ManagedProcess) -> ProcessObservation:
        pumps = tuple(
            task for task in (managed.stdout_task, managed.stderr_task) if task is not None
        )
        if pumps:
            await asyncio.gather(*pumps, return_exceptions=True)
        self._cancel_task(managed.watchdog_task)
        reason = managed.terminal_reason
        if reason == "global_timeout":
            status = ProcessStatus.TIMEOUT
        elif reason is not None:
            status = ProcessStatus.KILLED
        else:
            status = (
                ProcessStatus.COMPLETED
                if managed.process.returncode == 0
                else ProcessStatus.ERROR
            )
        return self._observation(managed, status)

    def _observation(
        self, managed: _ManagedProcess, status: ProcessStatus
    ) -> ProcessObservation:
        now_ms = int(time.time() * 1000)
        elapsed_ms = now_ms - managed.info.started_at_ms
        return ProcessObservation(
            status=status,
            exit_code=managed.process.returncode,
            stdout=managed.stdout.drain(),
            stderr=managed.stderr.drain(),
            pid=managed.info.pid,
            elapsed_ms=elapsed_ms,
            duration_ms=elapsed_ms if status is not ProcessStatus.RUNNING else 0,
            killed_by=managed.terminal_reason,
        )

    @staticmethod
    async def _pump(
        stream: asyncio.StreamReader | None, buffer: _StreamBuffer
    ) -> None:
        if stream is None:
            return
        while True:
            chunk = await stream.read(4096)
            if not chunk:
                return
            buffer.append(chunk.decode("utf-8", errors="replace"))

    def _owned_process(
        self, pid: int, owner_key: str | None
    ) -> _ManagedProcess | None:
        managed = self._processes.get(pid)
        if managed is None or managed.owner_key != owner_key:
            return None
        return managed

    def _discard_old_completed(self) -> None:
        if len(self._processes) <= 128:
            return
        for pid, managed in tuple(self._processes.items()):
            if managed.process.returncode is not None:
                self._processes.pop(pid, None)
            if len(self._processes) <= 128:
                break

    @staticmethod
    def _cancel_task(task: asyncio.Task[None] | None) -> None:
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()

    @staticmethod
    def _not_found(pid: int) -> ProcessObservation:
        return ProcessObservation(
            status=ProcessStatus.ERROR,
            pid=pid,
            stderr="process is not available for this session",
        )
