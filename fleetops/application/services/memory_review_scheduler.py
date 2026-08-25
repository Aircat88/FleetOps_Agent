"""Bounded, coalescing Review Job scheduler for Memory candidates."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import StrEnum
from uuid import uuid4
from typing import Protocol

from fleetops.domain.project import ProjectAccessContext


class ReviewTrigger(StrEnum):
    PERIODIC = "periodic_review"
    CONTEXT_COMPACTED = "context_compacted"
    MANUAL = "manual_remember"
    PROPOSE_MEMORY = "propose_memory"


@dataclass(frozen=True, slots=True)
class ReviewJob:
    job_id: str
    session_id: str
    actor_id: str
    project_id: str
    environment_id: str
    workspace_root: str
    scope_revision: int
    trigger: ReviewTrigger
    window_end: str
    status: str = "pending"
    attempts: int = 0
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    started_at: datetime | None = None
    completed_at: datetime | None = None
    prompt_id: str = ""
    prompt_runtime_version: str = ""
    prompt_runtime_sha256: str = ""
    review_model_id: str = ""
    review_input_tokens: int = 0
    review_output_tokens: int = 0
    review_timeout_seconds: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    duration_ms: int | None = None
    empty_reason: str | None = None
    source_cursor: str | None = None
    next_cursor: str | None = None
    result_count: int = 0
    last_error_code: str | None = None


@dataclass(frozen=True, slots=True)
class ReviewWorkerResult:
    success: bool
    next_cursor: str | None = None
    result_count: int = 0
    error_code: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0


class ReviewJobJournal(Protocol):
    async def save(self, job: ReviewJob) -> None: ...
    async def recoverable(self) -> tuple[ReviewJob, ...]: ...
    async def list_jobs(self, session_id: str) -> tuple[ReviewJob, ...]: ...
    async def increment_turn(self, session_id: str) -> int: ...
    async def reset_turns(self, session_id: str) -> None: ...
    async def latest_success_cursor(self, session_id: str) -> str | None: ...
    async def claim(self, job_id: str, *, owner: str, lease_seconds: float) -> bool: ...
    async def release(self, job_id: str, *, owner: str) -> None: ...
    async def reserve_daily_budget(
        self, job: ReviewJob, *, tokens: int, limit: int
    ) -> bool: ...


class MemoryReviewScheduler:
    def __init__(
        self, *, review_turn_interval: int = 5,
        worker: Callable[[ReviewJob], Awaitable[ReviewWorkerResult | bool]] | None = None,
        journal: ReviewJobJournal | None = None,
        prompt_audit: tuple[str, str, str] = ("", "", ""),
        daily_budget_tokens: int = 20_000,
        review_reservation_tokens: int = 5_200,
        review_model_id: str = "default",
        review_input_tokens: int = 4_000,
        review_output_tokens: int = 1_200,
        review_timeout_seconds: float = 8.0,
    ) -> None:
        if review_turn_interval < 1:
            raise ValueError("review interval must be positive")
        if (
            daily_budget_tokens < 1 or review_reservation_tokens < 1
            or not review_model_id.strip() or review_input_tokens < 1
            or review_output_tokens < 1 or review_timeout_seconds <= 0
        ):
            raise ValueError("review budget must be positive")
        self.review_turn_interval = review_turn_interval
        self._counts: dict[str, int] = {}
        self._jobs: dict[str, ReviewJob] = {}
        self._lock = asyncio.Lock()
        self._closed = False
        self._worker = worker
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._journal = journal
        self._prompt_audit = prompt_audit
        self._daily_budget_tokens = daily_budget_tokens
        self._review_reservation_tokens = review_reservation_tokens
        self._lease_owners: dict[str, str] = {}
        self._review_model_id = review_model_id
        self._review_input_tokens = review_input_tokens
        self._review_output_tokens = review_output_tokens
        self._review_timeout_seconds = review_timeout_seconds

    async def resume(self) -> None:
        if self._journal is None:
            return
        recovered = await self._journal.recoverable()
        async with self._lock:
            if self._closed:
                return
            for job in recovered:
                self._jobs[job.job_id] = job
                self._start_locked(job)

    async def record_run(self, access: ProjectAccessContext, *, window_end: str, trigger: ReviewTrigger = ReviewTrigger.PERIODIC) -> ReviewJob | None:
        async with self._lock:
            if self._closed:
                return None
            count = (
                await self._journal.increment_turn(access.session_id)
                if self._journal is not None else self._counts.get(access.session_id, 0) + 1
            )
            self._counts[access.session_id] = count
            if trigger is ReviewTrigger.PERIODIC and count < self.review_turn_interval:
                return None
            self._counts[access.session_id] = 0
            if self._journal is not None:
                await self._journal.reset_turns(access.session_id)
            cursor = (
                await self._journal.latest_success_cursor(access.session_id)
                if self._journal is not None else None
            )
            job = self._enqueue_locked(
                access, window_end=window_end, trigger=trigger, source_cursor=cursor,
            )
            await self._save(job)
            self._start_locked(job)
            return job

    async def enqueue(self, access: ProjectAccessContext, *, window_end: str, trigger: ReviewTrigger) -> ReviewJob | None:
        async with self._lock:
            if self._closed:
                return None
            self._counts[access.session_id] = 0
            if self._journal is not None:
                await self._journal.reset_turns(access.session_id)
            cursor = (
                await self._journal.latest_success_cursor(access.session_id)
                if self._journal is not None else None
            )
            job = self._enqueue_locked(
                access, window_end=window_end, trigger=trigger, source_cursor=cursor,
            )
            await self._save(job)
            self._start_locked(job)
            return job

    async def record_main_proposal(
        self, access: ProjectAccessContext, *, window_end: str
    ) -> ReviewJob | None:
        """Advance the review cursor for a successful main-Agent proposal.

        The durable completed job is an audit record of an intentional skip,
        not a second extraction. Any unfinished background extraction for the
        same session is cancellation-safe because it can only propose candidates.
        """

        async with self._lock:
            if self._closed:
                return None
            self._counts[access.session_id] = 0
            if self._journal is not None:
                await self._journal.reset_turns(access.session_id)
            skipped = tuple(
                item for item in self._jobs.values()
                if item.session_id == access.session_id
                and item.status in {"pending", "running", "retry"}
            )
            for item in skipped:
                cancelled = replace(
                    item, status="cancelled", next_cursor=window_end,
                    last_error_code="skipped_main_proposal",
                )
                self._jobs[item.job_id] = cancelled
                task = self._tasks.get(item.job_id)
                if task is not None:
                    task.cancel()
                await self._save(cancelled)
            cursor = (
                await self._journal.latest_success_cursor(access.session_id)
                if self._journal is not None else None
            )
            job = ReviewJob(
                f"review-{uuid4().hex}", access.session_id, access.actor_id,
                access.project_id, access.environment_id, access.workspace_root,
                access.scope_revision, ReviewTrigger.PROPOSE_MEMORY, window_end,
                status="completed", created_at=datetime.now(timezone.utc),
                completed_at=datetime.now(timezone.utc),
                prompt_id=self._prompt_audit[0],
                prompt_runtime_version=self._prompt_audit[1],
                prompt_runtime_sha256=self._prompt_audit[2],
                review_model_id=self._review_model_id,
                review_input_tokens=self._review_input_tokens,
                review_output_tokens=self._review_output_tokens,
                review_timeout_seconds=self._review_timeout_seconds,
                source_cursor=cursor, next_cursor=window_end,
                empty_reason="main_agent_proposal",
                last_error_code="skipped_main_proposal",
            )
            self._jobs[job.job_id] = job
            await self._save(job)
            return job

    def _enqueue_locked(
        self, access: ProjectAccessContext, *, window_end: str,
        trigger: ReviewTrigger, source_cursor: str | None,
    ) -> ReviewJob:
        existing = next((
            item for item in self._jobs.values()
            if item.session_id == access.session_id and item.status in {"pending", "running", "retry"}
        ), None)
        if existing is not None:
            # Keep the latest endpoint without creating parallel scans.
            updated = replace(existing, window_end=window_end)
            self._jobs[existing.job_id] = updated
            return updated
        job = ReviewJob(
            f"review-{uuid4().hex}", access.session_id, access.actor_id,
            access.project_id, access.environment_id, access.workspace_root,
            access.scope_revision, trigger, window_end,
            prompt_id=self._prompt_audit[0],
            prompt_runtime_version=self._prompt_audit[1],
            prompt_runtime_sha256=self._prompt_audit[2],
            review_model_id=self._review_model_id,
            review_input_tokens=self._review_input_tokens,
            review_output_tokens=self._review_output_tokens,
            review_timeout_seconds=self._review_timeout_seconds,
            source_cursor=source_cursor,
        )
        self._jobs[job.job_id] = job
        return job

    def _start_locked(self, job: ReviewJob) -> None:
        if self._worker is None or job.job_id in self._tasks:
            return
        self._tasks[job.job_id] = asyncio.create_task(
            self._execute(job.job_id), name=f"fleetops-memory-review-{job.job_id}",
        )

    async def _execute(self, job_id: str) -> None:
        succeeded = False
        try:
            job = await self.mark_running(job_id)
            if job is None or self._worker is None:
                return
            value = await self._worker(job)
            result = value if isinstance(value, ReviewWorkerResult) else ReviewWorkerResult(bool(value))
            succeeded = result.success
            completed = await self.complete(job_id, result=result)
            if completed is not None and completed.status == "completed" and completed.window_end != job.window_end:
                await self._enqueue_trailing(completed)
        except asyncio.CancelledError:
            raise
        except Exception:
            await self.complete(job_id, result=ReviewWorkerResult(False, error_code="worker_failed"))
        finally:
            self._tasks.pop(job_id, None)
            # Cancellation can skip `complete`; never strand a review lease until
            # its expiry when the local scheduler is shutting down.
            owner = self._lease_owners.pop(job_id, None)
            if owner is not None and self._journal is not None:
                await self._journal.release(job_id, owner=owner)
            if not succeeded and not self._closed:
                await asyncio.sleep(0.2)
                async with self._lock:
                    item = self._jobs.get(job_id)
                    if item is not None and item.status == "retry":
                        self._start_locked(item)

    async def list_jobs(self, session_id: str | None = None) -> tuple[ReviewJob, ...]:
        async with self._lock:
            values = tuple(self._jobs.values())
            return tuple(item for item in values if session_id is None or item.session_id == session_id)

    async def history(self, session_id: str) -> tuple[ReviewJob, ...]:
        persisted = await self._journal.list_jobs(session_id) if self._journal is not None else ()
        values = {item.job_id: item for item in persisted}
        async with self._lock:
            current = {item.job_id: item for item in self._jobs.values() if item.session_id == session_id}
        # In-memory state wins while an async journal save is in flight.
        values.update(current)
        return tuple(sorted(values.values(), key=lambda item: (item.created_at, item.job_id)))

    async def mark_running(self, job_id: str) -> ReviewJob | None:
        async with self._lock:
            item = self._jobs.get(job_id)
            if item is None or item.status not in {"pending", "retry"}:
                return None
            owner = f"review-{uuid4().hex}"
            if self._journal is not None:
                if not await self._journal.claim(job_id, owner=owner, lease_seconds=60.0):
                    return None
                reservation = item.review_input_tokens + item.review_output_tokens
                if not await self._journal.reserve_daily_budget(
                    item,
                    tokens=(reservation if reservation > 0 else self._review_reservation_tokens),
                    limit=self._daily_budget_tokens,
                ):
                    await self._journal.release(job_id, owner=owner)
                    updated = replace(item, status="failed", last_error_code="review_daily_budget_exceeded")
                    self._jobs[job_id] = updated
                    await self._save(updated)
                    return None
            self._lease_owners[job_id] = owner
            updated = replace(
                item, status="running", attempts=item.attempts + 1,
                started_at=datetime.now(timezone.utc), completed_at=None,
                duration_ms=None, empty_reason=None,
            )
            self._jobs[job_id] = updated
            await self._save(updated)
            return updated

    async def complete(self, job_id: str, *, result: ReviewWorkerResult) -> ReviewJob | None:
        async with self._lock:
            item = self._jobs.get(job_id)
            if item is None:
                return None
            status = "completed" if result.success else ("retry" if item.attempts < 3 else "failed")
            completed_at = datetime.now(timezone.utc)
            duration_ms = (
                max(0, round((completed_at - item.started_at).total_seconds() * 1000))
                if item.started_at is not None else None
            )
            self._jobs[job_id] = replace(
                item, status=status,
                completed_at=completed_at,
                next_cursor=(result.next_cursor if result.success else item.next_cursor),
                result_count=(result.result_count if result.success else item.result_count),
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                duration_ms=duration_ms,
                empty_reason=("no_candidate" if result.success and result.result_count == 0 else None),
                last_error_code=(None if result.success else result.error_code),
            )
            await self._save(self._jobs[job_id])
            owner = self._lease_owners.pop(job_id, None)
            if owner is not None and self._journal is not None:
                await self._journal.release(job_id, owner=owner)
            return self._jobs[job_id]

    async def _enqueue_trailing(self, completed: ReviewJob) -> None:
        """Run at most one follow-up scan for messages added during an active job."""
        async with self._lock:
            if self._closed:
                return
            access = ProjectAccessContext(
                completed.actor_id, completed.project_id, completed.session_id,
                completed.environment_id, completed.workspace_root, completed.scope_revision,
            )
            trailing = self._enqueue_locked(
                access, window_end=completed.window_end, trigger=completed.trigger,
                source_cursor=completed.next_cursor,
            )
            await self._save(trailing)
            self._start_locked(trailing)

    async def _save(self, job: ReviewJob) -> None:
        if self._journal is not None:
            await self._journal.save(job)

    async def cancel_and_drain(self) -> None:
        async with self._lock:
            self._closed = True
            tasks = tuple(self._tasks.values())
        if tasks:
            try:
                await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 30.0)
            except asyncio.TimeoutError:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        # A stopped process must leave unfinished work recoverable.  Journal writes
        # happen after releasing the scheduler lock so an active worker can finish.
        async with self._lock:
            recoverable = tuple(
                replace(item, status="retry")
                for item in self._jobs.values()
                if item.status in {"pending", "running", "retry"}
            )
            for item in recoverable:
                self._jobs[item.job_id] = item
        for item in recoverable:
            await self._save(item)
