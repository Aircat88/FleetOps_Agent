"""Durable Review Job journal owned by the Memory plugin data store."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from fleetops.application.services.memory_review_scheduler import ReviewJob, ReviewTrigger
from fleetops.infrastructure.memory.storage import MemoryStorage


class SQLiteReviewJobJournal:
    def __init__(self, storage: MemoryStorage) -> None:
        self._storage = storage

    async def save(self, job: ReviewJob) -> None:
        await asyncio.to_thread(self._save, job)

    def _save(self, job: ReviewJob) -> None:
        connection = self._storage.connect()
        try:
            connection.execute(
                """INSERT INTO memory_review_jobs(
                job_id,session_id,actor_id,project_id,environment_id,workspace_root,
                scope_revision,trigger,window_end,status,attempts,created_at,updated_at,
                started_at,completed_at,
                prompt_id,prompt_runtime_version,prompt_runtime_sha256,
                review_model_id,review_input_tokens,review_output_tokens,review_timeout_seconds,
                input_tokens,output_tokens,duration_ms,empty_reason,
                source_cursor,next_cursor,result_count,last_error_code
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(job_id) DO UPDATE SET
                  window_end=excluded.window_end,status=excluded.status,
                  attempts=excluded.attempts,updated_at=excluded.updated_at,
                  started_at=excluded.started_at,completed_at=excluded.completed_at,
                  prompt_id=excluded.prompt_id,
                  prompt_runtime_version=excluded.prompt_runtime_version,
                  prompt_runtime_sha256=excluded.prompt_runtime_sha256,
                  review_model_id=excluded.review_model_id,
                  review_input_tokens=excluded.review_input_tokens,
                  review_output_tokens=excluded.review_output_tokens,
                  review_timeout_seconds=excluded.review_timeout_seconds,
                  input_tokens=excluded.input_tokens,output_tokens=excluded.output_tokens,
                  duration_ms=excluded.duration_ms,empty_reason=excluded.empty_reason,
                  source_cursor=excluded.source_cursor,next_cursor=excluded.next_cursor,
                  result_count=excluded.result_count,last_error_code=excluded.last_error_code""",
                (
                    job.job_id, job.session_id, job.actor_id, job.project_id,
                    job.environment_id, job.workspace_root, job.scope_revision,
                    job.trigger.value, job.window_end, job.status, job.attempts,
                    job.created_at.isoformat(), datetime.now(timezone.utc).isoformat(),
                    job.started_at.isoformat() if job.started_at is not None else None,
                    job.completed_at.isoformat() if job.completed_at is not None else None,
                    job.prompt_id, job.prompt_runtime_version, job.prompt_runtime_sha256,
                    job.review_model_id, job.review_input_tokens,
                    job.review_output_tokens, job.review_timeout_seconds,
                    job.input_tokens, job.output_tokens, job.duration_ms, job.empty_reason,
                    job.source_cursor, job.next_cursor, job.result_count, job.last_error_code,
                ),
            )
            connection.commit()
        finally:
            connection.close()

    async def recoverable(self) -> tuple[ReviewJob, ...]:
        return await asyncio.to_thread(self._recoverable)

    async def list_jobs(self, session_id: str) -> tuple[ReviewJob, ...]:
        return await asyncio.to_thread(self._list_jobs, session_id)

    async def increment_turn(self, session_id: str) -> int:
        return await asyncio.to_thread(self._increment_turn, session_id)

    def _increment_turn(self, session_id: str) -> int:
        connection = self._storage.connect()
        try:
            connection.execute(
                "INSERT INTO memory_review_state(session_id,review_turn_count) VALUES (?,1) "
                "ON CONFLICT(session_id) DO UPDATE SET review_turn_count=review_turn_count+1",
                (session_id,),
            )
            row = connection.execute(
                "SELECT review_turn_count FROM memory_review_state WHERE session_id=?", (session_id,)
            ).fetchone()
            connection.commit()
            return int(row["review_turn_count"])
        finally:
            connection.close()

    async def reset_turns(self, session_id: str) -> None:
        await asyncio.to_thread(self._reset_turns, session_id)

    async def latest_success_cursor(self, session_id: str) -> str | None:
        return await asyncio.to_thread(self._latest_success_cursor, session_id)

    async def claim(self, job_id: str, *, owner: str, lease_seconds: float) -> bool:
        return await asyncio.to_thread(self._claim, job_id, owner, lease_seconds)

    async def release(self, job_id: str, *, owner: str) -> None:
        await asyncio.to_thread(self._release, job_id, owner)

    async def reserve_daily_budget(self, job: ReviewJob, *, tokens: int, limit: int) -> bool:
        return await asyncio.to_thread(self._reserve_daily_budget, job, tokens, limit)

    def _reset_turns(self, session_id: str) -> None:
        connection = self._storage.connect()
        try:
            connection.execute(
                "INSERT INTO memory_review_state(session_id,review_turn_count) VALUES (?,0) "
                "ON CONFLICT(session_id) DO UPDATE SET review_turn_count=0",
                (session_id,),
            )
            connection.commit()
        finally:
            connection.close()

    def _latest_success_cursor(self, session_id: str) -> str | None:
        connection = self._storage.connect()
        try:
            row = connection.execute(
                """SELECT next_cursor FROM memory_review_jobs
                WHERE session_id=? AND status='completed' AND next_cursor IS NOT NULL
                ORDER BY updated_at DESC, job_id DESC LIMIT 1""",
                (session_id,),
            ).fetchone()
            return str(row["next_cursor"]) if row is not None else None
        finally:
            connection.close()

    def _claim(self, job_id: str, owner: str, lease_seconds: float) -> bool:
        now = datetime.now(timezone.utc)
        connection = self._storage.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            updated = connection.execute(
                "UPDATE memory_review_jobs SET lease_owner=?,lease_expires_at=? WHERE job_id=? "
                "AND status IN ('pending','retry') AND (lease_expires_at IS NULL OR lease_expires_at<=?)",
                (owner, (now + timedelta(seconds=lease_seconds)).isoformat(), job_id, now.isoformat()),
            ).rowcount
            connection.commit()
            return bool(updated)
        finally:
            connection.close()

    def _release(self, job_id: str, owner: str) -> None:
        connection = self._storage.connect()
        try:
            connection.execute(
                "UPDATE memory_review_jobs SET lease_owner=NULL,lease_expires_at=NULL WHERE job_id=? AND lease_owner=?",
                (job_id, owner),
            )
            connection.commit()
        finally:
            connection.close()

    def _reserve_daily_budget(self, job: ReviewJob, tokens: int, limit: int) -> bool:
        if tokens < 1 or limit < tokens:
            return False
        day = datetime.now(timezone.utc).date().isoformat()
        connection = self._storage.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT tokens FROM memory_review_daily_usage WHERE actor_id=? AND project_id=? AND day=?",
                (job.actor_id, job.project_id, day),
            ).fetchone()
            used = int(row["tokens"]) if row is not None else 0
            if used + tokens > limit:
                connection.rollback()
                return False
            connection.execute(
                "INSERT INTO memory_review_daily_usage(actor_id,project_id,day,tokens) VALUES (?,?,?,?) "
                "ON CONFLICT(actor_id,project_id,day) DO UPDATE SET tokens=excluded.tokens",
                (job.actor_id, job.project_id, day, used + tokens),
            )
            connection.commit()
            return True
        finally:
            connection.close()

    def _recoverable(self) -> tuple[ReviewJob, ...]:
        connection = self._storage.connect()
        try:
            rows = connection.execute(
                "SELECT * FROM memory_review_jobs WHERE (status IN ('pending','retry') OR "
                "(status='running' AND (lease_expires_at IS NULL OR lease_expires_at<=?))) ORDER BY created_at",
                (datetime.now(timezone.utc).isoformat(),),
            ).fetchall()
            return tuple(_job_from_row(row, retry_running=True) for row in rows)
        finally:
            connection.close()

    def _list_jobs(self, session_id: str) -> tuple[ReviewJob, ...]:
        connection = self._storage.connect()
        try:
            rows = connection.execute(
                "SELECT * FROM memory_review_jobs WHERE session_id=? ORDER BY created_at,job_id",
                (session_id,),
            ).fetchall()
            return tuple(_job_from_row(row) for row in rows)
        finally:
            connection.close()


def _job_from_row(row, *, retry_running: bool = False) -> ReviewJob:
    return ReviewJob(
        job_id=str(row["job_id"]), session_id=str(row["session_id"]),
        actor_id=str(row["actor_id"]), project_id=str(row["project_id"]),
        environment_id=str(row["environment_id"]), workspace_root=str(row["workspace_root"]),
        scope_revision=int(row["scope_revision"]), trigger=ReviewTrigger(str(row["trigger"])),
        window_end=str(row["window_end"]),
        status=("retry" if retry_running and str(row["status"]) == "running" else str(row["status"])),
        attempts=int(row["attempts"]),
        created_at=datetime.fromisoformat(str(row["created_at"])),
        started_at=(datetime.fromisoformat(str(row["started_at"])) if row["started_at"] is not None else None),
        completed_at=(datetime.fromisoformat(str(row["completed_at"])) if row["completed_at"] is not None else None),
        prompt_id=str(row["prompt_id"]),
        prompt_runtime_version=str(row["prompt_runtime_version"]),
        prompt_runtime_sha256=str(row["prompt_runtime_sha256"]),
        review_model_id=str(row["review_model_id"]),
        review_input_tokens=int(row["review_input_tokens"]),
        review_output_tokens=int(row["review_output_tokens"]),
        review_timeout_seconds=float(row["review_timeout_seconds"]),
        input_tokens=int(row["input_tokens"]),
        output_tokens=int(row["output_tokens"]),
        duration_ms=(int(row["duration_ms"]) if row["duration_ms"] is not None else None),
        empty_reason=(str(row["empty_reason"]) if row["empty_reason"] is not None else None),
        source_cursor=(str(row["source_cursor"]) if row["source_cursor"] is not None else None),
        next_cursor=(str(row["next_cursor"]) if row["next_cursor"] is not None else None),
        result_count=int(row["result_count"]),
        last_error_code=(str(row["last_error_code"]) if row["last_error_code"] is not None else None),
    )
