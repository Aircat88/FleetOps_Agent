from __future__ import annotations

import asyncio

import pytest

from fleetops.application.services.memory_review_scheduler import (
    MemoryReviewScheduler, ReviewWorkerResult,
    ReviewTrigger,
)
from fleetops.domain.project import ProjectAccessContext
from fleetops.infrastructure.memory.storage import MemoryStorage


def _access() -> ProjectAccessContext:
    return ProjectAccessContext(
        "actor", "project", "session", "environment", "D:/workspace", 1,
    )


@pytest.mark.asyncio
async def test_review_jobs_coalesce_latest_window_while_retrying() -> None:
    scheduler = MemoryReviewScheduler()
    first = await scheduler.enqueue(
        _access(), window_end="message-1", trigger=ReviewTrigger.PERIODIC,
    )
    assert first is not None
    assert await scheduler.mark_running(first.job_id) is not None
    await scheduler.complete(first.job_id, result=ReviewWorkerResult(False))

    coalesced = await scheduler.enqueue(
        _access(), window_end="message-2", trigger=ReviewTrigger.MANUAL,
    )

    assert coalesced is not None
    assert coalesced.job_id == first.job_id
    assert coalesced.window_end == "message-2"
    assert len(await scheduler.list_jobs("session")) == 1


@pytest.mark.asyncio
async def test_shutdown_waits_for_active_review_and_keeps_its_result() -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def worker(_job) -> bool:
        started.set()
        await release.wait()
        return True

    scheduler = MemoryReviewScheduler(worker=worker)
    job = await scheduler.enqueue(
        _access(), window_end="message-1", trigger=ReviewTrigger.MANUAL,
    )
    assert job is not None
    await started.wait()

    closing = asyncio.create_task(scheduler.cancel_and_drain())
    await asyncio.sleep(0)
    release.set()
    await closing

    jobs = await scheduler.list_jobs("session")
    assert len(jobs) == 1
    assert jobs[0].status == "completed"


@pytest.mark.asyncio
async def test_completed_review_cursor_bounds_the_next_job(tmp_path) -> None:
    storage = MemoryStorage(tmp_path / "memory")
    await storage.initialize()

    async def worker(_job) -> ReviewWorkerResult:
        return ReviewWorkerResult(True, next_cursor="message-2")

    scheduler = MemoryReviewScheduler(worker=worker, journal=storage.review_journal)
    first = await scheduler.enqueue(
        _access(), window_end="message-2", trigger=ReviewTrigger.MANUAL,
    )
    assert first is not None
    for _ in range(20):
        jobs = await scheduler.list_jobs("session")
        if jobs and jobs[0].status == "completed":
            break
        await asyncio.sleep(0.01)

    second = await scheduler.enqueue(
        _access(), window_end="message-3", trigger=ReviewTrigger.PERIODIC,
    )

    assert second is not None
    assert second.source_cursor == "message-2"


@pytest.mark.asyncio
async def test_running_review_gets_one_trailing_job_for_new_window() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def worker(_job) -> ReviewWorkerResult:
        nonlocal calls
        calls += 1
        if calls == 1:
            started.set()
            await release.wait()
        return ReviewWorkerResult(True, next_cursor=f"message-{calls}")

    scheduler = MemoryReviewScheduler(worker=worker)
    first = await scheduler.enqueue(
        _access(), window_end="message-1", trigger=ReviewTrigger.MANUAL,
    )
    assert first is not None
    await started.wait()
    coalesced = await scheduler.enqueue(
        _access(), window_end="message-2", trigger=ReviewTrigger.MANUAL,
    )
    assert coalesced is not None and coalesced.job_id == first.job_id
    release.set()
    for _ in range(40):
        jobs = await scheduler.list_jobs("session")
        if len(jobs) == 2 and all(job.status == "completed" for job in jobs):
            break
        await asyncio.sleep(0.01)

    assert calls == 2
    assert len(await scheduler.list_jobs("session")) == 2


@pytest.mark.asyncio
async def test_main_agent_proposal_cancels_pending_review_and_advances_cursor() -> None:
    scheduler = MemoryReviewScheduler()
    pending = await scheduler.enqueue(
        _access(), window_end="message-2", trigger=ReviewTrigger.PERIODIC,
    )
    assert pending is not None

    skipped = await scheduler.record_main_proposal(_access(), window_end="message-3")

    assert skipped is not None
    jobs = {item.job_id: item for item in await scheduler.list_jobs("session")}
    assert jobs[pending.job_id].status == "cancelled"
    assert jobs[pending.job_id].next_cursor == "message-3"
    assert skipped.status == "completed"
    assert skipped.next_cursor == "message-3"
