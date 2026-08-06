"""Windows process driver without Session or policy ownership."""

from __future__ import annotations

import asyncio
import ctypes
from ctypes import wintypes
import hashlib
import os
import subprocess
import time
from dataclasses import dataclass, field
from secrets import token_urlsafe

from fleetops.application.ports.local_execution import (
    LocalDriverProcessHandle,
    LocalExecutionSettingsSnapshot,
    LocalProcessLaunch,
    LocalProcessObservation,
    LocalProcessStatus,
)


class _JobObjectBasicLimitInformation(ctypes.Structure):
    _fields_ = (
        ("per_process_user_time_limit", ctypes.c_longlong),
        ("per_job_user_time_limit", ctypes.c_longlong),
        ("limit_flags", wintypes.DWORD),
        ("minimum_working_set_size", ctypes.c_size_t),
        ("maximum_working_set_size", ctypes.c_size_t),
        ("active_process_limit", wintypes.DWORD),
        ("affinity", ctypes.c_size_t),
        ("priority_class", wintypes.DWORD),
        ("scheduling_class", wintypes.DWORD),
    )


class _IoCounters(ctypes.Structure):
    _fields_ = (
        ("read_operation_count", ctypes.c_ulonglong),
        ("write_operation_count", ctypes.c_ulonglong),
        ("other_operation_count", ctypes.c_ulonglong),
        ("read_transfer_count", ctypes.c_ulonglong),
        ("write_transfer_count", ctypes.c_ulonglong),
        ("other_transfer_count", ctypes.c_ulonglong),
    )


class _JobObjectExtendedLimitInformation(ctypes.Structure):
    _fields_ = (
        ("basic_limit_information", _JobObjectBasicLimitInformation),
        ("io_info", _IoCounters),
        ("process_memory_limit", ctypes.c_size_t),
        ("job_memory_limit", ctypes.c_size_t),
        ("peak_process_memory_used", ctypes.c_size_t),
        ("peak_job_memory_used", ctypes.c_size_t),
    )


class _WindowsJobObject:
    _KILL_ON_CLOSE = 0x00002000
    _EXTENDED_LIMIT_INFORMATION = 9
    _PROCESS_TERMINATE = 0x0001
    _PROCESS_SET_QUOTA = 0x0100

    def __init__(self, kernel32, handle: int) -> None:
        self._kernel32 = kernel32
        self._handle = handle

    @classmethod
    def create_for_process(cls, pid: int) -> _WindowsJobObject:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = (
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        )
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.OpenProcess.argtypes = (
            wintypes.DWORD,
            wintypes.BOOL,
            wintypes.DWORD,
        )
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.AssignProcessToJobObject.argtypes = (
            wintypes.HANDLE,
            wintypes.HANDLE,
        )
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
        kernel32.TerminateJobObject.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL

        job_handle = kernel32.CreateJobObjectW(None, None)
        if not job_handle:
            raise ctypes.WinError(ctypes.get_last_error())
        process_handle = None
        try:
            limits = _JobObjectExtendedLimitInformation()
            limits.basic_limit_information.limit_flags = cls._KILL_ON_CLOSE
            if not kernel32.SetInformationJobObject(
                job_handle,
                cls._EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(limits),
                ctypes.sizeof(limits),
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            process_handle = kernel32.OpenProcess(
                cls._PROCESS_TERMINATE | cls._PROCESS_SET_QUOTA,
                False,
                pid,
            )
            if not process_handle:
                raise ctypes.WinError(ctypes.get_last_error())
            if not kernel32.AssignProcessToJobObject(job_handle, process_handle):
                raise ctypes.WinError(ctypes.get_last_error())
            return cls(kernel32, job_handle)
        except Exception:
            kernel32.CloseHandle(job_handle)
            raise
        finally:
            if process_handle:
                kernel32.CloseHandle(process_handle)

    def terminate(self) -> bool:
        return bool(
            self._handle
            and self._kernel32.TerminateJobObject(self._handle, 1)
        )

    def close(self) -> None:
        if self._handle:
            self._kernel32.CloseHandle(self._handle)
            self._handle = 0


@dataclass
class _StreamBuffer:
    pending_limit: int
    tail_limit: int
    pending: str = ""
    tail: str = ""
    truncated: bool = False

    def append(self, value: str) -> None:
        self.pending += value
        self.tail = (self.tail + value)[-self.tail_limit:]
        if len(self.pending) > self.pending_limit:
            self.pending = self.pending[-self.pending_limit:]
            self.truncated = True

    def drain(self) -> str:
        value = self.pending
        self.pending = ""
        if self.truncated:
            value = "[earlier output truncated]\n" + value
            self.truncated = False
        return value


@dataclass
class _DrivenProcess:
    process: asyncio.subprocess.Process
    info: LocalDriverProcessHandle
    settings: LocalExecutionSettingsSnapshot
    stdout: _StreamBuffer
    stderr: _StreamBuffer
    job: _WindowsJobObject
    stdout_task: asyncio.Task[None] | None = None
    stderr_task: asyncio.Task[None] | None = None
    watchdog_task: asyncio.Task[None] | None = None
    terminal_reason: str | None = None
    last_progress_hash: str | None = None
    unchanged_polls: int = 0
    lifecycle_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class WindowsLocalProcessDriver:
    executor_version = "fleetops-tool-executor-v4"

    def __init__(self, *, settings: LocalExecutionSettingsSnapshot) -> None:
        self._settings = settings
        self._processes: dict[str, _DrivenProcess] = {}
        self._lock = asyncio.Lock()

    async def start(
        self, launch: LocalProcessLaunch
    ) -> tuple[LocalDriverProcessHandle, LocalProcessObservation]:
        if launch.settings != self._settings:
            raise ValueError("local process launch settings do not match driver settings")
        if not os.path.isdir(launch.canonical_cwd):
            raise ValueError(f"working directory does not exist: {launch.canonical_cwd}")
        process = await asyncio.create_subprocess_exec(
            "pwsh.exe",
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            launch.command,
            cwd=launch.canonical_cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=(
                subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            ),
        )
        try:
            job = _WindowsJobObject.create_for_process(process.pid or 0)
        except Exception:
            process.kill()
            await process.wait()
            raise
        info = LocalDriverProcessHandle(
            driver_id=f"driver-{token_urlsafe(18)}",
            pid=process.pid or 0,
            started_at_ms=int(time.time() * 1000),
        )
        driven = _DrivenProcess(
            process=process,
            info=info,
            settings=launch.settings,
            stdout=_StreamBuffer(
                launch.settings.pending_output_limit_chars,
                launch.settings.tail_output_limit_chars,
            ),
            stderr=_StreamBuffer(
                launch.settings.pending_output_limit_chars,
                launch.settings.tail_output_limit_chars,
            ),
            job=job,
        )
        driven.stdout_task = asyncio.create_task(
            self._pump(process.stdout, driven.stdout),
            name=f"local-stdout-{info.pid}",
        )
        driven.stderr_task = asyncio.create_task(
            self._pump(process.stderr, driven.stderr),
            name=f"local-stderr-{info.pid}",
        )
        driven.watchdog_task = asyncio.create_task(
            self._watchdog(driven), name=f"local-timeout-{info.pid}"
        )
        async with self._lock:
            self._processes[info.driver_id] = driven
            self._discard_old_completed()
        try:
            observation = await self._observe_driven(driven)
        except asyncio.CancelledError:
            async with driven.lifecycle_lock:
                if driven.process.returncode is None:
                    await self._terminate_locked(driven, "run_cancelled")
            raise
        except Exception:
            async with driven.lifecycle_lock:
                if driven.process.returncode is None:
                    await self._terminate_locked(driven, "driver_start_failed")
            raise
        return info, observation

    async def observe(self, driver_id: str) -> LocalProcessObservation:
        driven = self._processes.get(driver_id)
        if driven is None:
            return LocalProcessObservation(
                status=LocalProcessStatus.ERROR,
                stderr="process driver resource is unavailable",
                reason_code="local_driver_process_not_found",
            )
        return await self._observe_driven(driven)

    async def kill(
        self, driver_id: str, reason: str
    ) -> LocalProcessObservation:
        driven = self._processes.get(driver_id)
        if driven is None:
            return LocalProcessObservation(
                status=LocalProcessStatus.ERROR,
                stderr="process driver resource is unavailable",
                reason_code="local_driver_process_not_found",
            )
        async with driven.lifecycle_lock:
            if driven.process.returncode is not None:
                return await self._completed(driven)
            return await self._terminate_locked(driven, reason)

    async def cleanup_all(self) -> None:
        async with self._lock:
            processes = tuple(self._processes.values())
        for driven in processes:
            if driven.process.returncode is None:
                try:
                    async with driven.lifecycle_lock:
                        await self._terminate_locked(driven, "application_shutdown")
                except Exception:
                    pass
            else:
                await self._completed(driven)
            self._cancel_task(driven.watchdog_task)
        async with self._lock:
            self._processes.clear()

    async def _observe_driven(
        self, driven: _DrivenProcess
    ) -> LocalProcessObservation:
        async with driven.lifecycle_lock:
            if driven.process.returncode is None:
                try:
                    await asyncio.wait_for(
                        asyncio.shield(driven.process.wait()),
                        driven.settings.observe_window_ms / 1000.0,
                    )
                except asyncio.TimeoutError:
                    pass
            await asyncio.sleep(0.05)
            if driven.process.returncode is not None:
                return await self._completed(driven)
            if (
                not driven.stdout.tail
                and not driven.stderr.tail
                and int(time.time() * 1000) - driven.info.started_at_ms < 2_000
            ):
                return self._observation(driven, LocalProcessStatus.RUNNING)
            progress_hash = hashlib.sha256(
                (driven.stdout.tail[-512:] + driven.stderr.tail[-512:]).encode(
                    "utf-8"
                )
            ).hexdigest()
            if progress_hash == driven.last_progress_hash:
                driven.unchanged_polls += 1
            else:
                driven.last_progress_hash = progress_hash
                driven.unchanged_polls = 1
            if driven.unchanged_polls >= driven.settings.doom_loop_threshold:
                return await self._terminate_locked(driven, "doom_loop")
            return self._observation(driven, LocalProcessStatus.RUNNING)

    async def _watchdog(self, driven: _DrivenProcess) -> None:
        try:
            await asyncio.sleep(driven.settings.global_timeout_ms / 1000.0)
            async with driven.lifecycle_lock:
                if driven.process.returncode is None:
                    await self._terminate_locked(driven, "global_timeout")
        except asyncio.CancelledError:
            return

    async def _terminate_locked(
        self, driven: _DrivenProcess, reason: str
    ) -> LocalProcessObservation:
        driven.terminal_reason = reason
        await self._force_kill_tree(driven, driven.settings.termination_grace_ms)
        return await self._completed(driven)

    @staticmethod
    async def _force_kill_tree(
        driven: _DrivenProcess, grace_ms: int
    ) -> None:
        process = driven.process
        if not driven.job.terminate() and process.returncode is None:
            process.kill()
        if process.returncode is None:
            try:
                await asyncio.wait_for(process.wait(), timeout=grace_ms / 1000.0)
            except asyncio.TimeoutError:
                process.kill()

    async def _completed(
        self, driven: _DrivenProcess
    ) -> LocalProcessObservation:
        driven.job.close()
        pumps = tuple(
            task
            for task in (driven.stdout_task, driven.stderr_task)
            if task is not None
        )
        if pumps:
            await asyncio.gather(*pumps, return_exceptions=True)
        self._cancel_task(driven.watchdog_task)
        reason = driven.terminal_reason
        if reason == "global_timeout":
            status = LocalProcessStatus.TIMEOUT
        elif reason == "run_cancelled":
            status = LocalProcessStatus.CANCELLED
        elif reason is not None:
            status = LocalProcessStatus.KILLED
        else:
            status = LocalProcessStatus.EXITED
        return self._observation(driven, status)

    @staticmethod
    def _observation(
        driven: _DrivenProcess, status: LocalProcessStatus
    ) -> LocalProcessObservation:
        elapsed_ms = int(time.time() * 1000) - driven.info.started_at_ms
        return LocalProcessObservation(
            status=status,
            exit_code=driven.process.returncode,
            stdout=driven.stdout.drain(),
            stderr=driven.stderr.drain(),
            pid=driven.info.pid,
            elapsed_ms=elapsed_ms,
            duration_ms=(
                elapsed_ms if status is not LocalProcessStatus.RUNNING else 0
            ),
            reason_code=driven.terminal_reason,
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

    def _discard_old_completed(self) -> None:
        if len(self._processes) <= 128:
            return
        for driver_id, driven in tuple(self._processes.items()):
            if driven.process.returncode is not None:
                driven.job.close()
                self._cancel_task(driven.watchdog_task)
                self._processes.pop(driver_id, None)
            if len(self._processes) <= 128:
                break

    @staticmethod
    def _cancel_task(task: asyncio.Task[None] | None) -> None:
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()
