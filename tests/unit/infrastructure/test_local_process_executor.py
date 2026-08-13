from __future__ import annotations

import asyncio
import ctypes
from ctypes import wintypes
import os

import pytest

from fleetops.application.ports.audit import LocalProcessAuditRecord
from fleetops.application.ports.local_execution import LocalExecutionSettingsSnapshot
from fleetops.application.services.local_execution import normalize_local_execution
from fleetops.application.services.local_process_service import LocalExecutionService
from fleetops.infrastructure.local.process_executor import (
    WindowsLocalProcessDriver,
)
from fleetops.application.ports.local_execution import LocalProcessStatus as ProcessStatus
from fleetops.infrastructure.shell.powershell_ast import PowerShellAstParser
from fleetops.testing.fake_ports import MemoryAuditPort


pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows local executor")


TEST_SETTINGS = LocalExecutionSettingsSnapshot(
    observe_window_ms=100,
    global_timeout_ms=5_000,
    pending_output_limit_chars=256_000,
    tail_output_limit_chars=1_000_000,
    doom_loop_threshold=8,
    termination_grace_ms=3_000,
)


def execution(
    tmp_path,
    *,
    action: str = "start",
    command: str = "",
    process_id: str | None = None,
    session_id: str = "session-1",
    run_id: str = "run-1",
    settings: LocalExecutionSettingsSnapshot = TEST_SETTINGS,
):
    return normalize_local_execution(
        action=action,
        command_text=command,
        working_directory=str(tmp_path),
        shell_dialect="powershell",
        process_id=process_id,
        workspace_root=str(tmp_path),
        session_id=session_id,
        source_run_id=run_id,
        source_call_id=f"call-{action}",
        retention_scope="run",
        settings=settings,
        parser=PowerShellAstParser(timeout_seconds=15.0),
        policy_version="test-policy-v1",
        executor_version=WindowsLocalProcessDriver.executor_version,
    )


def execution_service(
    settings: LocalExecutionSettingsSnapshot = TEST_SETTINGS,
    audit: MemoryAuditPort | None = None,
) -> LocalExecutionService:
    return LocalExecutionService(
        WindowsLocalProcessDriver(settings=settings),
        settings,
        audit or MemoryAuditPort(),
    )


def pid_exists(pid: int) -> bool:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return False
    try:
        exit_code = wintypes.DWORD()
        return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))) and exit_code.value == 259
    finally:
        kernel32.CloseHandle(handle)


def test_powershell_ast_parser_reuses_worker_and_cached_tree():
    parser = PowerShellAstParser(timeout_seconds=15.0)
    try:
        first = parser.parse("Get-Command python")
        assert parser._worker is not None
        worker_pid = parser._worker.pid

        second = parser.parse("Get-Command python")

        assert second is first
        assert parser._worker is not None
        assert parser._worker.pid == worker_pid
    finally:
        parser.close()


@pytest.mark.asyncio
async def test_local_process_captures_incremental_output_without_duplication(tmp_path):
    executor = execution_service()
    first = await executor.start(
        execution(
            tmp_path,
            command="Write-Output first; Start-Sleep -Seconds 2; Write-Output second",
        )
    )
    assert first.status is ProcessStatus.RUNNING
    first_output = first.stdout
    for _ in range(15):
        if "first" in first_output:
            break
        observed = await executor.observe(
            execution(tmp_path, action="observe", process_id=first.process_id)
        )
        first_output += observed.stdout
    assert "first" in first_output

    await asyncio.sleep(2.1)
    second = await executor.observe(
        execution(tmp_path, action="observe", process_id=first.process_id)
    )

    assert second.status is ProcessStatus.EXITED
    assert "first" not in second.stdout
    assert "second" in second.stdout
    await executor.cleanup_all()


@pytest.mark.asyncio
async def test_local_process_kill_is_session_scoped_and_reports_reason(tmp_path):
    executor = execution_service()
    process = await executor.start(
        execution(tmp_path, command="Start-Sleep -Seconds 10")
    )

    denied = await executor.kill(
        execution(
            tmp_path,
            action="kill",
            process_id=process.process_id,
            session_id="session-2",
        )
    )
    killed = await executor.kill(
        execution(tmp_path, action="kill", process_id=process.process_id)
    )

    assert denied.status is ProcessStatus.ERROR
    assert denied.reason_code == "local_process_unavailable"
    assert killed.status is ProcessStatus.KILLED
    assert killed.reason_code == "agent_requested"
    await executor.cleanup_all()


@pytest.mark.asyncio
async def test_concurrent_starts_allow_only_one_process_per_session(tmp_path):
    executor = execution_service()

    results = await asyncio.gather(
        executor.start(execution(tmp_path, command="cmd.exe /c ping -n 10 127.0.0.1")),
        executor.start(execution(tmp_path, command="cmd.exe /c ping -n 10 127.0.0.1")),
        return_exceptions=True,
    )

    assert sum(not isinstance(item, Exception) for item in results) == 1
    assert sum(
        isinstance(item, ValueError)
        and str(item) == "a Session may have only one active local process"
        for item in results
    ) == 1
    await executor.cleanup_all()


@pytest.mark.asyncio
async def test_run_scoped_read_processes_can_start_concurrently(tmp_path):
    executor = execution_service()

    results = await asyncio.gather(
        executor.start(execution(tmp_path, command="Start-Sleep -Seconds 1")),
        executor.start(execution(tmp_path, command="Start-Sleep -Seconds 1")),
    )

    assert all(item.status in {ProcessStatus.RUNNING, ProcessStatus.EXITED} for item in results)
    await executor.cleanup_all()


@pytest.mark.asyncio
async def test_global_timeout_runs_without_agent_polling(tmp_path):
    timeout_settings = TEST_SETTINGS.model_copy(update={"global_timeout_ms": 1_000})
    executor = execution_service(timeout_settings)
    started = await executor.start(
        execution(
            tmp_path,
            command="Write-Output ready; Start-Sleep -Seconds 10",
            settings=timeout_settings,
        )
    )
    assert started.status is ProcessStatus.RUNNING
    await asyncio.sleep(1.2)
    observation = await executor.observe(
        execution(
            tmp_path,
            action="observe",
            process_id=started.process_id,
            settings=timeout_settings,
        )
    )

    assert observation.status is ProcessStatus.TIMEOUT
    assert observation.reason_code == "global_timeout"
    await executor.cleanup_all()


@pytest.mark.asyncio
async def test_executor_rejects_execution_settings_mismatch(tmp_path):
    timeout_settings = TEST_SETTINGS.model_copy(update={"global_timeout_ms": 1_000})
    executor = execution_service(timeout_settings)

    with pytest.raises(ValueError, match="settings"):
        await executor.start(
            execution(tmp_path, command="Write-Output should-not-run")
        )


@pytest.mark.asyncio
async def test_unchanged_output_triggers_doom_loop(tmp_path):
    doom_settings = TEST_SETTINGS.model_copy(
        update={"observe_window_ms": 10}
    )
    executor = execution_service(doom_settings)
    started = await executor.start(
        execution(
            tmp_path,
            command="Write-Output ready; Start-Sleep -Seconds 10",
            settings=doom_settings,
        )
    )
    assert started.status is ProcessStatus.RUNNING
    output = started.stdout
    observation = started
    for _ in range(100):
        if "ready" in output:
            break
        observation = await executor.observe(
            execution(
                tmp_path,
                action="observe",
                process_id=started.process_id,
                settings=doom_settings,
            )
        )
        output += observation.stdout
    assert "ready" in output
    for _ in range(7):
        observation = await executor.observe(
            execution(
                tmp_path,
                action="observe",
                process_id=started.process_id,
                settings=doom_settings,
            )
        )

    assert observation.status is ProcessStatus.KILLED
    assert observation.reason_code == "doom_loop"
    await executor.cleanup_all()


@pytest.mark.asyncio
async def test_run_and_session_cleanup_settle_owned_processes(tmp_path):
    executor = execution_service()
    run_process = await executor.start(
        execution(tmp_path, command="Start-Sleep -Seconds 10", run_id="run-1")
    )
    await executor.cleanup_run("session-1", "run-1")
    cancelled = await executor.observe(
        execution(
            tmp_path,
            action="observe",
            process_id=run_process.process_id,
            run_id="run-2",
        )
    )
    assert cancelled.status is ProcessStatus.CANCELLED

    other = await executor.start(
        execution(tmp_path, command="Start-Sleep -Seconds 10", run_id="run-2")
    )
    await executor.cleanup_session("session-1")
    settled = await executor.observe(
        execution(
            tmp_path,
            action="observe",
            process_id=other.process_id,
            run_id="run-3",
        )
    )
    assert settled.status is ProcessStatus.KILLED
    assert settled.reason_code == "session_closed"
    await executor.cleanup_all()


@pytest.mark.asyncio
async def test_process_lifecycle_audit_is_correlated_and_excludes_command_output(tmp_path):
    audit = MemoryAuditPort()
    executor = execution_service(audit=audit)
    started = await executor.start(
        execution(tmp_path, command="Write-Output secret-output; Start-Sleep -Seconds 10")
    )
    await executor.observe(
        execution(tmp_path, action="observe", process_id=started.process_id)
    )
    await executor.kill(
        execution(tmp_path, action="kill", process_id=started.process_id)
    )
    second = await executor.start(
        execution(tmp_path, command="Start-Sleep -Seconds 10", run_id="run-2")
    )
    await executor.cleanup_session("session-1", "session_expired")

    records = [
        record for record in audit.records
        if isinstance(record, LocalProcessAuditRecord)
    ]
    events = [record.event for record in records]
    assert "local_process_starting" in events
    assert "local_process_started" in events
    assert "local_process_observed" in events
    assert "local_process_killed" in events
    assert "local_process_settled" in events
    first_records = [record for record in records if record.process_id == started.process_id]
    assert all(record.execution_digest for record in first_records)
    assert all(record.settings_digest == TEST_SETTINGS.digest for record in first_records)
    assert all(record.session_id == "session-1" for record in first_records)
    assert all(record.source_run_id == "run-1" for record in first_records)
    serialized = "\n".join(record.model_dump_json() for record in records)
    assert "secret-output" not in serialized
    assert "Start-Sleep" not in serialized
    assert any(
        record.process_id == second.process_id
        and record.settlement_reason == "session_expired"
        for record in records
    )
    await executor.cleanup_all()


@pytest.mark.asyncio
async def test_mandatory_start_audit_failure_prevents_process_side_effect(tmp_path):
    marker = tmp_path / "must-not-exist.txt"
    audit = MemoryAuditPort(fail_on_event="local_process_starting")
    executor = execution_service(audit=audit)

    with pytest.raises(OSError, match="audit"):
        await executor.start(
            execution(
                tmp_path,
                command="Set-Content -LiteralPath must-not-exist.txt -Value denied",
            )
        )

    assert not marker.exists()
    assert await executor.active_processes("session-1") == ()
    await executor.cleanup_all()


@pytest.mark.asyncio
async def test_post_start_audit_failure_is_exposed_and_retryable(tmp_path):
    audit = MemoryAuditPort(fail_on_event="local_process_started")
    executor = execution_service(audit=audit)
    started = await executor.start(
        execution(tmp_path, command="Start-Sleep -Seconds 10")
    )

    issues = await executor.health_issues()
    assert len(issues) == 1
    assert issues[0].code == "audit_finalization_failed"
    assert issues[0].process_id == started.process_id
    assert issues[0].audit_event == "local_process_started"
    assert len(await executor.retry_audit_finalizations()) == 1

    audit.fail_on_event = None
    assert await executor.retry_audit_finalizations() == ()
    assert any(
        isinstance(record, LocalProcessAuditRecord)
        and record.event == "local_process_started"
        and record.process_id == started.process_id
        for record in audit.records
    )
    await executor.cleanup_all()


@pytest.mark.asyncio
async def test_session_cleanup_terminates_parent_and_spawned_child_process(tmp_path):
    tree_settings = TEST_SETTINGS.model_copy(
        update={"global_timeout_ms": 30_000, "doom_loop_threshold": 100}
    )
    executor = execution_service(tree_settings)
    try:
        started = await executor.start(
            execution(
                tmp_path,
                command=(
                    "$child = Start-Process -FilePath pwsh.exe "
                    "-ArgumentList @('-NoLogo','-NoProfile','-NonInteractive',"
                    "'-Command','Start-Sleep -Seconds 30') -PassThru; "
                    "Write-Output $child.Id; Start-Sleep -Seconds 30"
                ),
                settings=tree_settings,
            )
        )
        output = started.stdout
        child_ids: list[int] = []
        for _ in range(20):
            child_ids = [
                int(line) for line in output.splitlines() if line.strip().isdigit()
            ]
            if child_ids:
                break
            observed = await executor.observe(
                execution(
                    tmp_path,
                    action="observe",
                    process_id=started.process_id,
                    settings=tree_settings,
                )
            )
            output += observed.stdout
        assert child_ids
        child_pid = child_ids[-1]
        assert started.pid is not None
        assert pid_exists(started.pid)
        assert pid_exists(child_pid)

        await executor.cleanup_session("session-1")
        for _ in range(20):
            if not pid_exists(started.pid) and not pid_exists(child_pid):
                break
            await asyncio.sleep(0.1)

        assert not pid_exists(started.pid)
        assert not pid_exists(child_pid)
    finally:
        await executor.cleanup_all()
