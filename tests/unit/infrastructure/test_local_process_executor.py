from __future__ import annotations

import asyncio
import os

import pytest

from fleetops.infrastructure.local.process_executor import (
    LocalProcessExecutor,
    ProcessStatus,
)


pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows local executor")


@pytest.mark.asyncio
async def test_local_process_captures_incremental_output_without_duplication(tmp_path):
    executor = LocalProcessExecutor(
        default_observe_window_ms=100,
        global_timeout_ms=5_000,
    )
    process = await executor.start(
        "Write-Output first; Start-Sleep -Seconds 2; Write-Output second",
        str(tmp_path),
        owner_key="session-1",
    )

    first = await executor.observe(process.pid, 1_500, owner_key="session-1")
    second = await executor.observe(process.pid, 3_000, owner_key="session-1")

    assert first.status is ProcessStatus.RUNNING
    assert "first" in first.stdout
    assert second.status is ProcessStatus.COMPLETED
    assert "first" not in second.stdout
    assert "second" in second.stdout
    await executor.cleanup_orphans()


@pytest.mark.asyncio
async def test_local_process_kill_is_owner_scoped_and_reports_reason(tmp_path):
    executor = LocalProcessExecutor(global_timeout_ms=5_000)
    process = await executor.start(
        "Start-Sleep -Seconds 10",
        str(tmp_path),
        owner_key="session-1",
    )

    denied = await executor.kill(process.pid, owner_key="session-2")
    killed = await executor.kill(process.pid, owner_key="session-1")

    assert denied.status is ProcessStatus.ERROR
    assert killed.status is ProcessStatus.KILLED
    assert killed.killed_by == "agent_requested"
    await executor.cleanup_orphans()


@pytest.mark.asyncio
async def test_concurrent_starts_allow_only_one_process_per_owner(tmp_path):
    executor = LocalProcessExecutor(global_timeout_ms=5_000)

    results = await asyncio.gather(
        executor.start(
            "Start-Sleep -Seconds 10",
            str(tmp_path),
            owner_key="session-1",
        ),
        executor.start(
            "Start-Sleep -Seconds 10",
            str(tmp_path),
            owner_key="session-1",
        ),
        return_exceptions=True,
    )

    assert sum(not isinstance(item, Exception) for item in results) == 1
    assert sum(
        isinstance(item, ValueError)
        and str(item) == "an owner may have only one active local process"
        for item in results
    ) == 1
    await executor.cleanup_orphans()


@pytest.mark.asyncio
async def test_global_timeout_runs_without_agent_polling(tmp_path):
    executor = LocalProcessExecutor(global_timeout_ms=3_000)
    process = await executor.start(
        "Write-Output ready; Start-Sleep -Seconds 10",
        str(tmp_path),
        owner_key="session-1",
    )

    started = await executor.observe(process.pid, 1_500, owner_key="session-1")
    assert started.status is ProcessStatus.RUNNING
    assert "ready" in started.stdout
    await asyncio.sleep(2)
    observation = await executor.observe(process.pid, 50, owner_key="session-1")

    assert observation.status is ProcessStatus.TIMEOUT
    assert observation.killed_by == "global_timeout"
    await executor.cleanup_orphans()


@pytest.mark.asyncio
async def test_unchanged_output_triggers_doom_loop(tmp_path):
    executor = LocalProcessExecutor(global_timeout_ms=5_000)
    process = await executor.start(
        "Write-Output ready; Start-Sleep -Seconds 10",
        str(tmp_path),
        owner_key="session-1",
    )

    started = await executor.observe(process.pid, 1_500, owner_key="session-1")
    assert started.status is ProcessStatus.RUNNING
    assert "ready" in started.stdout
    observation = None
    for _ in range(7):
        observation = await executor.observe(
            process.pid, 10, owner_key="session-1"
        )

    assert observation is not None
    assert observation.status is ProcessStatus.KILLED
    assert observation.killed_by == "doom_loop"
    await executor.cleanup_orphans()
