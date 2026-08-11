"""SQLite implementation of the authoritative FleetOps Session Store."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from collections.abc import Mapping
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from threading import RLock
from typing import Any, Iterator

from pydantic import TypeAdapter

from fleetops.application.ports.artifact import ArtifactMetadata, RedactionClass

from fleetops.agents.fleetops.session_store import (
    MessageKind,
    MessageRecord,
    MessageRole,
    RunRecord,
    RunStatus,
    SessionMode,
    SessionPhase,
    SessionRecord,
    SessionStatus,
    SessionStorageUsage,
    SessionUsage,
    TERMINAL_RUN_STATUSES,
)
from fleetops.agents.fleetops.tool_calls import (
    TERMINAL_TOOL_CALL_STATUSES,
    ToolCallRecord,
    ToolCallStatus,
    require_tool_call_transition,
)
from fleetops.agents.fleetops.plan import TaskPlan, TaskPlanDecision, TaskPlanStatus
from fleetops.application.services.action_plan_service import (
    ActionPlan,
    ApprovalRecord,
    ApprovalSubject,
    ExecutionAuthorization,
)
from fleetops.application.services.approval_service import PersistedApprovalState


SCHEMA_VERSION = 5
_APPROVAL_SUBJECT_ADAPTER = TypeAdapter(ApprovalSubject)


class SessionStoreSchemaError(RuntimeError):
    pass


class SQLiteSessionStore:
    def __init__(self, path: Path, *, busy_timeout_ms: int = 5_000) -> None:
        self.path = Path(path).expanduser().resolve()
        self._busy_timeout_ms = busy_timeout_ms
        self._async_lock = asyncio.Lock()
        self._thread_lock = RLock()

    async def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        async with self._async_lock:
            await asyncio.to_thread(self._initialize_sync)

    async def close(self) -> None:
        return None

    def _initialize_sync(self) -> None:
        with self._thread_lock, self._transaction() as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS schema_meta "
                "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
            row = connection.execute("SELECT MAX(version) AS version FROM schema_meta").fetchone()
            version = int(row["version"] or 0)
            if version > SCHEMA_VERSION:
                raise SessionStoreSchemaError(
                    f"database schema {version} is newer than supported {SCHEMA_VERSION}"
                )
            migrations = (
                self._migration_1,
                self._migration_2,
                self._migration_3,
                self._migration_4,
                self._migration_5,
            )
            for next_version in range(version + 1, SCHEMA_VERSION + 1):
                migrations[next_version - 1](connection)
                connection.execute(
                    "INSERT INTO schema_meta(version, applied_at) VALUES (?, ?)",
                    (next_version, _dump_datetime(datetime.now(timezone.utc))),
                )

    @staticmethod
    def _migration_1(connection: sqlite3.Connection) -> None:
        connection.executescript(
            """
            CREATE TABLE sessions (
                session_id TEXT PRIMARY KEY,
                actor_id TEXT NOT NULL,
                environment_id TEXT NOT NULL,
                agent_id TEXT NOT NULL,
                agent_version TEXT NOT NULL,
                workflow_id TEXT NOT NULL,
                workflow_version TEXT NOT NULL,
                prompt_version TEXT NOT NULL,
                model_id TEXT NOT NULL,
                tool_names_json TEXT NOT NULL,
                policy_version TEXT NOT NULL,
                status TEXT NOT NULL,
                phase TEXT NOT NULL,
                mode TEXT NOT NULL,
                workspace_root TEXT NOT NULL,
                machine_scope_json TEXT NOT NULL,
                scope_revision INTEGER NOT NULL CHECK(scope_revision >= 1),
                config_revision INTEGER NOT NULL CHECK(config_revision >= 1),
                revision INTEGER NOT NULL CHECK(revision >= 1),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                usage_json TEXT NOT NULL
            );
            CREATE TABLE runs (
                run_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
                trigger TEXT NOT NULL,
                status TEXT NOT NULL,
                model_id TEXT NOT NULL,
                agent_snapshot_json TEXT NOT NULL,
                workflow_snapshot_json TEXT NOT NULL,
                prompt_snapshot_json TEXT NOT NULL,
                toolset_snapshot_json TEXT NOT NULL,
                policy_snapshot_json TEXT NOT NULL,
                started_at TEXT,
                completed_at TEXT,
                cancel_reason TEXT,
                input_tokens INTEGER NOT NULL DEFAULT 0,
                output_tokens INTEGER NOT NULL DEFAULT 0,
                cached_tokens INTEGER NOT NULL DEFAULT 0,
                llm_latency_ms INTEGER NOT NULL DEFAULT 0,
                tool_latency_ms INTEGER NOT NULL DEFAULT 0,
                estimated_cost REAL
            );
            CREATE UNIQUE INDEX one_active_run_per_session
                ON runs(session_id) WHERE status IN ('pending', 'running');
            CREATE TABLE messages (
                message_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
                run_id TEXT REFERENCES runs(run_id) ON DELETE SET NULL,
                sequence INTEGER NOT NULL,
                role TEXT NOT NULL,
                kind TEXT NOT NULL,
                content TEXT,
                protocol_json TEXT NOT NULL,
                coverage_start_message_id TEXT,
                coverage_end_message_id TEXT,
                tail_start_message_id TEXT,
                created_at TEXT NOT NULL,
                UNIQUE(session_id, sequence)
            );
            CREATE TABLE tool_calls (
                part_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
                source_run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                source_message_id TEXT NOT NULL REFERENCES messages(message_id) ON DELETE CASCADE,
                source_call_id TEXT NOT NULL,
                tool_name TEXT NOT NULL,
                arguments_json TEXT NOT NULL,
                arguments_digest TEXT NOT NULL,
                status TEXT NOT NULL,
                effect_kind TEXT NOT NULL,
                dispatch_started INTEGER NOT NULL DEFAULT 0,
                operation_run_id TEXT,
                operation_call_id TEXT,
                task_plan_id TEXT,
                task_plan_revision INTEGER,
                action_plan_id TEXT,
                action_plan_hash TEXT,
                approval_id TEXT,
                authorization_id TEXT,
                grant_id TEXT,
                result_json TEXT,
                error_json TEXT,
                artifact_ids_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                started_at TEXT,
                completed_at TEXT,
                record_revision INTEGER NOT NULL CHECK(record_revision >= 1),
                UNIQUE(session_id, source_message_id, source_call_id)
            );
            """
        )

    @staticmethod
    def _migration_2(connection: sqlite3.Connection) -> None:
        connection.executescript(
            """
            CREATE TABLE task_plans (
                plan_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
                revision INTEGER NOT NULL,
                status TEXT NOT NULL,
                plan_json TEXT NOT NULL,
                plan_hash TEXT NOT NULL,
                created_at TEXT NOT NULL,
                decided_at TEXT,
                UNIQUE(session_id, revision)
            );
            CREATE TABLE action_plans (
                action_plan_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
                source_tool_call_key TEXT NOT NULL,
                status TEXT NOT NULL,
                plan_json TEXT NOT NULL,
                plan_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE authorizations (
                authorization_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
                approval_id TEXT,
                action_plan_id TEXT NOT NULL,
                subject_digest TEXT NOT NULL,
                max_uses INTEGER NOT NULL,
                used_count INTEGER NOT NULL DEFAULT 0,
                expires_at TEXT,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE reusable_grants (
                grant_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
                rule_json TEXT NOT NULL,
                scope_revision INTEGER NOT NULL,
                config_revision INTEGER NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                revoked_at TEXT
            );
            """
        )

    @staticmethod
    def _migration_3(connection: sqlite3.Connection) -> None:
        connection.executescript(
            """
            CREATE TABLE artifacts (
                artifact_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
                run_id TEXT REFERENCES runs(run_id) ON DELETE SET NULL,
                tool_call_part_id TEXT REFERENCES tool_calls(part_id) ON DELETE SET NULL,
                media_type TEXT NOT NULL,
                byte_count INTEGER NOT NULL,
                line_count INTEGER,
                sha256 TEXT NOT NULL,
                storage_key TEXT NOT NULL,
                redaction_class TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE cleanup_tombstones (
                session_id TEXT PRIMARY KEY,
                artifact_keys_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                completed_at TEXT
            );
            """
        )

    @staticmethod
    def _migration_4(connection: sqlite3.Connection) -> None:
        connection.executescript(
            """
            ALTER TABLE action_plans ADD COLUMN subject_json TEXT;
            ALTER TABLE action_plans ADD COLUMN approval_json TEXT;
            ALTER TABLE action_plans ADD COLUMN decided_at TEXT;
            ALTER TABLE authorizations ADD COLUMN authorization_json TEXT;
            """
        )

    @staticmethod
    def _migration_5(connection: sqlite3.Connection) -> None:
        connection.executescript(
            """
            ALTER TABLE runs ADD COLUMN llm_calls INTEGER NOT NULL DEFAULT 0;
            ALTER TABLE runs ADD COLUMN tool_calls INTEGER NOT NULL DEFAULT 0;
            """
        )

    async def create_session(self, record: SessionRecord) -> None:
        await self._write(self._create_session_sync, record)

    def _create_session_sync(self, record: SessionRecord) -> None:
        with self._transaction() as connection:
            connection.execute(
                "INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                _session_values(record),
            )

    async def get_session(self, session_id: str) -> SessionRecord | None:
        return await self._read(self._get_session_sync, session_id)

    def _get_session_sync(self, session_id: str) -> SessionRecord | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
        return _session_from_row(row) if row is not None else None

    async def list_sessions(self, actor_id: str | None = None) -> tuple[SessionRecord, ...]:
        return await self._read(self._list_sessions_sync, actor_id)

    def _list_sessions_sync(self, actor_id: str | None) -> tuple[SessionRecord, ...]:
        query = "SELECT * FROM sessions"
        values: tuple[Any, ...] = ()
        if actor_id is not None:
            query += " WHERE actor_id = ?"
            values = (actor_id,)
        query += " ORDER BY updated_at DESC, session_id"
        with self._connection() as connection:
            rows = connection.execute(query, values).fetchall()
        return tuple(_session_from_row(row) for row in rows)

    async def compare_and_set_session(
        self, record: SessionRecord, *, expected_revision: int
    ) -> bool:
        return await self._write(self._cas_session_sync, record, expected_revision)

    def _cas_session_sync(self, record: SessionRecord, expected_revision: int) -> bool:
        with self._transaction() as connection:
            result = connection.execute(
                """UPDATE sessions SET actor_id=?, environment_id=?, agent_id=?,
                agent_version=?, workflow_id=?, workflow_version=?, prompt_version=?,
                model_id=?, tool_names_json=?, policy_version=?, status=?, phase=?, mode=?,
                workspace_root=?, machine_scope_json=?, scope_revision=?, config_revision=?,
                revision=?, created_at=?, updated_at=?, expires_at=?, usage_json=?
                WHERE session_id=? AND revision=?""",
                (*_session_values(record)[1:], record.session_id, expected_revision),
            )
            return result.rowcount == 1

    async def claim_run(self, record: RunRecord, *, expected_session_revision: int) -> bool:
        return await self._write(self._claim_run_sync, record, expected_session_revision)

    def _claim_run_sync(self, record: RunRecord, expected_revision: int) -> bool:
        if record.status not in {RunStatus.PENDING, RunStatus.RUNNING}:
            raise ValueError("claimed Run must be pending or running")
        with self._transaction() as connection:
            session = connection.execute(
                "SELECT revision, status FROM sessions WHERE session_id=?", (record.session_id,)
            ).fetchone()
            if session is None or session["revision"] != expected_revision:
                return False
            try:
                connection.execute(
                    """INSERT INTO runs(
                    run_id, session_id, trigger, status, model_id,
                    agent_snapshot_json, workflow_snapshot_json,
                    prompt_snapshot_json, toolset_snapshot_json,
                    policy_snapshot_json, started_at, completed_at, cancel_reason,
                    input_tokens, output_tokens, cached_tokens, llm_latency_ms,
                    tool_latency_ms, estimated_cost, llm_calls, tool_calls
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    _run_values(record),
                )
            except sqlite3.IntegrityError as exc:
                if "one_active_run_per_session" in str(exc) or "UNIQUE" in str(exc):
                    return False
                raise
            connection.execute(
                "UPDATE sessions SET status='running', revision=revision+1, updated_at=? "
                "WHERE session_id=? AND revision=?",
                (_dump_datetime(datetime.now(timezone.utc)), record.session_id, expected_revision),
            )
            return True

    async def finish_run(self, record: RunRecord) -> bool:
        return await self._write(self._finish_run_sync, record)

    def _finish_run_sync(self, record: RunRecord) -> bool:
        if record.status not in TERMINAL_RUN_STATUSES:
            raise ValueError("finished Run must be terminal")
        with self._transaction() as connection:
            current = connection.execute(
                "SELECT status, session_id FROM runs WHERE run_id=?", (record.run_id,)
            ).fetchone()
            if current is None or RunStatus(current["status"]) not in {
                RunStatus.PENDING,
                RunStatus.RUNNING,
            }:
                return False
            result = connection.execute(
                """UPDATE runs SET status=?, completed_at=?, cancel_reason=?, llm_calls=?,
                tool_calls=?, input_tokens=?,
                output_tokens=?, cached_tokens=?, llm_latency_ms=?, tool_latency_ms=?,
                estimated_cost=? WHERE run_id=?""",
                (
                    record.status.value,
                    _dump_optional_datetime(record.completed_at),
                    record.cancel_reason,
                    record.llm_calls,
                    record.tool_calls,
                    record.input_tokens,
                    record.output_tokens,
                    record.cached_tokens,
                    record.llm_latency_ms,
                    record.tool_latency_ms,
                    record.estimated_cost,
                    record.run_id,
                ),
            )
            session = connection.execute(
                "SELECT usage_json FROM sessions WHERE session_id=?",
                (current["session_id"],),
            ).fetchone()
            if session is None:
                raise RuntimeError("Run Session disappeared during completion")
            usage = SessionUsage(**json.loads(session["usage_json"]))
            cost = (
                None
                if usage.estimated_cost is None or record.estimated_cost is None
                else usage.estimated_cost + record.estimated_cost
            )
            accumulated = SessionUsage(
                total_runs=usage.total_runs + 1,
                total_llm_calls=usage.total_llm_calls + record.llm_calls,
                total_tool_calls=usage.total_tool_calls + record.tool_calls,
                input_tokens=usage.input_tokens + record.input_tokens,
                output_tokens=usage.output_tokens + record.output_tokens,
                cached_tokens=usage.cached_tokens + record.cached_tokens,
                llm_latency_ms=usage.llm_latency_ms + record.llm_latency_ms,
                tool_latency_ms=usage.tool_latency_ms + record.tool_latency_ms,
                estimated_cost=cost,
            )
            connection.execute(
                "UPDATE sessions SET usage_json=? WHERE session_id=?",
                (_dump_json(asdict(accumulated)), current["session_id"]),
            )
            return result.rowcount == 1

    async def get_run(self, run_id: str) -> RunRecord | None:
        return await self._read(self._get_run_sync, run_id)

    def _get_run_sync(self, run_id: str) -> RunRecord | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM runs WHERE run_id=?", (run_id,)
            ).fetchone()
        return _run_from_row(row) if row is not None else None

    async def list_runs(self, session_id: str) -> tuple[RunRecord, ...]:
        return await self._read(self._list_runs_sync, session_id)

    def _list_runs_sync(self, session_id: str) -> tuple[RunRecord, ...]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM runs WHERE session_id=? ORDER BY started_at, run_id",
                (session_id,),
            ).fetchall()
        return tuple(_run_from_row(row) for row in rows)

    async def append_message(self, record: MessageRecord) -> None:
        await self._write(self._append_message_sync, record)

    def _append_message_sync(self, record: MessageRecord) -> None:
        with self._transaction() as connection:
            connection.execute(
                "INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                _message_values(record),
            )

    async def append_assistant_message(
        self, message: MessageRecord, tool_calls: tuple[ToolCallRecord, ...]
    ) -> None:
        await self._write(self._append_assistant_sync, message, tool_calls)

    def _append_assistant_sync(
        self, message: MessageRecord, tool_calls: tuple[ToolCallRecord, ...]
    ) -> None:
        if message.role is not MessageRole.ASSISTANT:
            raise ValueError("assistant Message transaction requires assistant role")
        if any(call.source_message_id != message.message_id for call in tool_calls):
            raise ValueError("ToolCall source_message_id must match assistant Message")
        with self._transaction() as connection:
            connection.execute(
                "INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                _message_values(message),
            )
            for call in tool_calls:
                connection.execute(
                    "INSERT INTO tool_calls VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    _tool_call_values(call),
                )

    async def list_messages(self, session_id: str) -> tuple[MessageRecord, ...]:
        return await self._read(self._list_messages_sync, session_id)

    def _list_messages_sync(self, session_id: str) -> tuple[MessageRecord, ...]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM messages WHERE session_id=? ORDER BY sequence", (session_id,)
            ).fetchall()
        return tuple(_message_from_row(row) for row in rows)

    async def list_tool_calls(self, session_id: str) -> tuple[ToolCallRecord, ...]:
        return await self._read(self._list_tool_calls_sync, session_id)

    def _list_tool_calls_sync(self, session_id: str) -> tuple[ToolCallRecord, ...]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM tool_calls WHERE session_id=? ORDER BY created_at, part_id",
                (session_id,),
            ).fetchall()
        return tuple(_tool_call_from_row(row) for row in rows)

    async def transition_tool_call(
        self,
        part_id: str,
        expected_status: ToolCallStatus,
        replacement: ToolCallRecord,
    ) -> bool:
        return await self._write(
            self._transition_tool_call_sync, part_id, expected_status, replacement
        )

    def _transition_tool_call_sync(
        self,
        part_id: str,
        expected_status: ToolCallStatus,
        replacement: ToolCallRecord,
    ) -> bool:
        require_tool_call_transition(expected_status, replacement.status)
        if replacement.part_id != part_id:
            raise ValueError("replacement ToolCall identity does not match")
        with self._transaction() as connection:
            result = connection.execute(
                """UPDATE tool_calls SET status=?, dispatch_started=?, operation_run_id=?,
                operation_call_id=?, task_plan_id=?, task_plan_revision=?, action_plan_id=?,
                action_plan_hash=?, approval_id=?, authorization_id=?, grant_id=?, result_json=?,
                error_json=?, artifact_ids_json=?, started_at=?, completed_at=?, record_revision=?
                WHERE part_id=? AND status=? AND record_revision=?""",
                (
                    replacement.status.value,
                    int(replacement.dispatch_started),
                    replacement.operation_run_id,
                    replacement.operation_call_id,
                    replacement.task_plan_id,
                    replacement.task_plan_revision,
                    replacement.action_plan_id,
                    replacement.action_plan_hash,
                    replacement.approval_id,
                    replacement.authorization_id,
                    replacement.grant_id,
                    _dump_optional_json(replacement.result),
                    _dump_optional_json(replacement.error),
                    _dump_json(replacement.artifact_ids),
                    _dump_optional_datetime(replacement.started_at),
                    _dump_optional_datetime(replacement.completed_at),
                    replacement.record_revision,
                    part_id,
                    expected_status.value,
                    replacement.record_revision - 1,
                ),
            )
            return result.rowcount == 1

    async def mark_tool_call_running(
        self,
        session_id: str,
        source_call_id: str,
        *,
        operation_run_id: str,
        operation_call_id: str,
    ) -> bool:
        return await self._write(
            self._mark_tool_call_running_sync,
            session_id,
            source_call_id,
            operation_run_id,
            operation_call_id,
        )

    def _mark_tool_call_running_sync(
        self,
        session_id: str,
        source_call_id: str,
        operation_run_id: str,
        operation_call_id: str,
    ) -> bool:
        now = datetime.now(timezone.utc)
        with self._transaction() as connection:
            row = connection.execute(
                """SELECT * FROM tool_calls
                WHERE session_id=? AND source_call_id=? AND status='pending'
                ORDER BY created_at DESC LIMIT 1""",
                (session_id, source_call_id),
            ).fetchone()
            if row is None:
                return False
            current = _tool_call_from_row(row)
            replacement = current.transition(
                ToolCallStatus.RUNNING,
                now=now,
                operation_run_id=operation_run_id,
                operation_call_id=operation_call_id,
                dispatch_started=True,
            )
            result = connection.execute(
                """UPDATE tool_calls SET status=?, dispatch_started=1,
                operation_run_id=?, operation_call_id=?, started_at=?, record_revision=?
                WHERE part_id=? AND status='pending' AND record_revision=?""",
                (
                    replacement.status.value,
                    replacement.operation_run_id,
                    replacement.operation_call_id,
                    _dump_datetime(now),
                    replacement.record_revision,
                    current.part_id,
                    current.record_revision,
                ),
            )
            return result.rowcount == 1

    async def finish_tool_call(
        self,
        session_id: str,
        source_call_id: str,
        *,
        status: ToolCallStatus,
        result: Mapping[str, Any] | None,
        error: Mapping[str, Any] | None,
        artifact_ids: tuple[str, ...],
    ) -> bool:
        return await self._write(
            self._finish_tool_call_sync,
            session_id,
            source_call_id,
            status,
            result,
            error,
            artifact_ids,
        )

    def _finish_tool_call_sync(
        self,
        session_id: str,
        source_call_id: str,
        status: ToolCallStatus,
        result: Mapping[str, Any] | None,
        error: Mapping[str, Any] | None,
        artifact_ids: tuple[str, ...],
    ) -> bool:
        if status not in TERMINAL_TOOL_CALL_STATUSES:
            raise ValueError("ToolCall finish requires a terminal status")
        now = datetime.now(timezone.utc)
        with self._transaction() as connection:
            row = connection.execute(
                """SELECT * FROM tool_calls
                WHERE session_id=? AND source_call_id=? AND status IN ('pending','running')
                ORDER BY created_at DESC LIMIT 1""",
                (session_id, source_call_id),
            ).fetchone()
            if row is None:
                return False
            current = _tool_call_from_row(row)
            replacement = current.transition(
                status,
                now=now,
                result=result,
                error=error,
                artifact_ids=artifact_ids,
            )
            updated = connection.execute(
                """UPDATE tool_calls SET status=?, result_json=?, error_json=?,
                artifact_ids_json=?, completed_at=?, record_revision=?
                WHERE part_id=? AND status=? AND record_revision=?""",
                (
                    replacement.status.value,
                    _dump_optional_json(replacement.result),
                    _dump_optional_json(replacement.error),
                    _dump_json(replacement.artifact_ids),
                    _dump_datetime(now),
                    replacement.record_revision,
                    current.part_id,
                    current.status.value,
                    current.record_revision,
                ),
            )
            for reference in replacement.artifact_ids:
                artifact_id = (
                    reference.removeprefix("artifact://")
                    if reference.startswith("artifact://")
                    else reference
                )
                connection.execute(
                    """UPDATE artifacts SET tool_call_part_id=?
                    WHERE artifact_id=? AND session_id=?""",
                    (current.part_id, artifact_id, session_id),
                )
            return updated.rowcount == 1

    async def recover_incomplete_tool_calls(self) -> tuple[ToolCallRecord, ...]:
        return await self._write(self._recover_incomplete_sync)

    def _recover_incomplete_sync(self) -> tuple[ToolCallRecord, ...]:
        recovered: list[ToolCallRecord] = []
        now = datetime.now(timezone.utc)
        with self._transaction() as connection:
            rows = connection.execute(
                """SELECT tc.* FROM tool_calls AS tc
                JOIN sessions AS s ON s.session_id=tc.session_id
                LEFT JOIN action_plans AS ap ON ap.action_plan_id=tc.action_plan_id
                LEFT JOIN task_plans AS tp ON tp.plan_id=tc.task_plan_id
                WHERE tc.status IN ('pending', 'running')
                AND NOT (
                    tc.status='pending'
                    AND s.phase='awaiting_effect_approval'
                    AND ap.status IN ('pending', 'approved', 'executing')
                )
                AND NOT (
                    tc.status='pending'
                    AND s.phase='awaiting_plan_approval'
                    AND tp.status='proposed'
                )"""
            ).fetchall()
            for row in rows:
                current = _tool_call_from_row(row)
                target = (
                    ToolCallStatus.UNKNOWN
                    if current.status is ToolCallStatus.RUNNING
                    and current.dispatch_started
                    and current.effect_kind not in {"none", "read"}
                    else ToolCallStatus.INTERRUPTED
                )
                replacement = current.transition(target, now=now)
                connection.execute(
                    "UPDATE tool_calls SET status=?, completed_at=?, record_revision=? WHERE part_id=?",
                    (
                        target.value,
                        _dump_datetime(now),
                        replacement.record_revision,
                        current.part_id,
                    ),
                )
                recovered.append(replacement)
        return tuple(recovered)

    async def present_task_plan(
        self, plan: TaskPlan, *, source_run_id: str
    ) -> TaskPlan:
        return await self._write(
            self._present_task_plan_sync, plan, source_run_id
        )

    def _present_task_plan_sync(
        self, plan: TaskPlan, source_run_id: str
    ) -> TaskPlan:
        now = datetime.now(timezone.utc)
        with self._transaction() as connection:
            session = connection.execute(
                "SELECT mode FROM sessions WHERE session_id=?", (plan.session_id,)
            ).fetchone()
            if session is None:
                raise KeyError(plan.session_id)
            pending = connection.execute(
                """SELECT * FROM tool_calls
                WHERE session_id=? AND source_run_id=? AND status='pending'
                AND dispatch_started=0 AND effect_kind NOT IN ('none','read')
                AND task_plan_id IS NULL AND action_plan_id IS NULL
                ORDER BY created_at, part_id""",
                (plan.session_id, source_run_id),
            ).fetchall()
            if len(pending) != 1:
                raise RuntimeError(
                    "TaskPlan must bind exactly one suspended write ToolCall"
                )
            mode = SessionMode(session["mode"])
            status = TaskPlanStatus.APPROVED if mode is SessionMode.FULL_AUTO else TaskPlanStatus.PROPOSED
            stored = plan.model_copy(
                update={"status": status, "decided_at": (now if status is TaskPlanStatus.APPROVED else None)}
            )
            connection.execute(
                "UPDATE task_plans SET status='superseded', decided_at=? "
                "WHERE session_id=? AND status='proposed'",
                (_dump_datetime(now), plan.session_id),
            )
            connection.execute(
                "INSERT INTO task_plans VALUES (?,?,?,?,?,?,?,?)",
                (
                    stored.plan_id,
                    stored.session_id,
                    stored.revision,
                    stored.status.value,
                    _dump_json(stored.model_dump(mode="json")),
                    stored.content_hash,
                    _dump_datetime(stored.created_at),
                    _dump_optional_datetime(stored.decided_at),
                ),
            )
            linked = connection.execute(
                """UPDATE tool_calls SET task_plan_id=?, task_plan_revision=?,
                record_revision=record_revision+1
                WHERE part_id=? AND status='pending' AND dispatch_started=0
                AND task_plan_id IS NULL AND action_plan_id IS NULL""",
                (stored.plan_id, stored.revision, pending[0]["part_id"]),
            )
            if linked.rowcount != 1:
                raise RuntimeError(
                    "TaskPlan failed to bind its suspended write ToolCall"
                )
            phase = (
                SessionPhase.EXECUTING
                if mode is SessionMode.FULL_AUTO
                else SessionPhase.AWAITING_PLAN_APPROVAL
            )
            connection.execute(
                "UPDATE sessions SET phase=?, revision=revision+1, updated_at=? WHERE session_id=?",
                (phase.value, _dump_datetime(now), plan.session_id),
            )
        return stored

    async def save_action_plan(self, plan: ActionPlan) -> None:
        await self._write(self._save_action_plan_sync, plan)

    def _save_action_plan_sync(self, plan: ActionPlan) -> None:
        with self._transaction() as connection:
            connection.execute(
                """INSERT INTO action_plans(
                action_plan_id, session_id, source_tool_call_key, status,
                plan_json, plan_hash, created_at, subject_json
                ) VALUES (?,?,?,?,?,?,?,?)""",
                (
                    plan.plan_id,
                    plan.session_id,
                    f"{plan.source_run_id}:{plan.source_call_id}",
                    "pending",
                    plan.model_dump_json(),
                    plan.action_plan_hash,
                    _dump_datetime(plan.created_at),
                    plan.subject.model_dump_json(),
                ),
            )
            linked = connection.execute(
                """UPDATE tool_calls SET action_plan_id=?, action_plan_hash=?,
                record_revision=record_revision+1
                WHERE part_id=(
                    SELECT part_id FROM tool_calls
                    WHERE session_id=? AND source_call_id=? AND status='pending'
                    ORDER BY created_at DESC, part_id DESC LIMIT 1
                ) AND status='pending' AND action_plan_id IS NULL""",
                (
                    plan.plan_id,
                    plan.action_plan_hash,
                    plan.session_id,
                    plan.source_call_id,
                ),
            )
            if linked.rowcount != 1:
                raise RuntimeError("ActionPlan must link exactly one pending ToolCall")

    async def get_action_plan(
        self, session_id: str, plan_id: str
    ) -> ActionPlan | None:
        return await self._read(self._get_action_plan_sync, session_id, plan_id)

    def _get_action_plan_sync(
        self, session_id: str, plan_id: str
    ) -> ActionPlan | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT plan_json FROM action_plans WHERE session_id=? AND action_plan_id=?",
                (session_id, plan_id),
            ).fetchone()
        return ActionPlan.model_validate_json(row["plan_json"]) if row else None

    async def update_action_plan(
        self, plan: ActionPlan, *, status: str
    ) -> bool:
        return await self._write(self._update_action_plan_sync, plan, status)

    def _update_action_plan_sync(self, plan: ActionPlan, status: str) -> bool:
        with self._transaction() as connection:
            result = connection.execute(
                """UPDATE action_plans SET status=?, plan_json=?
                WHERE action_plan_id=? AND session_id=? AND plan_hash=?""",
                (
                    status,
                    plan.model_dump_json(),
                    plan.plan_id,
                    plan.session_id,
                    plan.action_plan_hash,
                ),
            )
            return result.rowcount == 1

    async def get_action_plan_approval_state(
        self, session_id: str, plan_id: str
    ) -> PersistedApprovalState | None:
        return await self._read(
            self._get_action_plan_approval_state_sync, session_id, plan_id
        )

    def _get_action_plan_approval_state_sync(
        self, session_id: str, plan_id: str
    ) -> PersistedApprovalState | None:
        with self._connection() as connection:
            row = connection.execute(
                """SELECT ap.status, ap.plan_json, ap.subject_json,
                ap.approval_json, a.authorization_json
                FROM action_plans AS ap
                LEFT JOIN authorizations AS a
                  ON a.action_plan_id=ap.action_plan_id
                WHERE ap.session_id=? AND ap.action_plan_id=?""",
                (session_id, plan_id),
            ).fetchone()
        if row is None:
            return None
        plan = ActionPlan.model_validate_json(row["plan_json"])
        subject = (
            _APPROVAL_SUBJECT_ADAPTER.validate_json(row["subject_json"])
            if row["subject_json"]
            else plan.subject
        )
        return PersistedApprovalState(
            status=row["status"],
            subject=subject,
            approval=(
                ApprovalRecord.model_validate_json(row["approval_json"])
                if row["approval_json"]
                else None
            ),
            authorization=(
                ExecutionAuthorization.model_validate_json(
                    row["authorization_json"]
                )
                if row["authorization_json"]
                else None
            ),
        )

    async def get_pending_action_plan(
        self, session_id: str
    ) -> tuple[ActionPlan, PersistedApprovalState] | None:
        return await self._read(self._get_pending_action_plan_sync, session_id)

    def _get_pending_action_plan_sync(
        self, session_id: str
    ) -> tuple[ActionPlan, PersistedApprovalState] | None:
        with self._connection() as connection:
            row = connection.execute(
                """SELECT action_plan_id, plan_json FROM action_plans
                WHERE session_id=? AND status IN ('pending','approved','executing')
                ORDER BY created_at DESC LIMIT 1""",
                (session_id,),
            ).fetchone()
        if row is None:
            return None
        plan = ActionPlan.model_validate_json(row["plan_json"])
        state = self._get_action_plan_approval_state_sync(
            session_id, row["action_plan_id"]
        )
        assert state is not None
        return plan, state

    async def save_action_step_subject(
        self, plan: ActionPlan, subject: ApprovalSubject
    ) -> bool:
        return await self._write(
            self._save_action_step_subject_sync, plan, subject
        )

    def _save_action_step_subject_sync(
        self, plan: ActionPlan, subject: ApprovalSubject
    ) -> bool:
        with self._transaction() as connection:
            result = connection.execute(
                """UPDATE action_plans SET subject_json=?
                WHERE action_plan_id=? AND session_id=? AND plan_hash=?
                AND status='pending'""",
                (
                    subject.model_dump_json(),
                    plan.plan_id,
                    plan.session_id,
                    plan.action_plan_hash,
                ),
            )
            return result.rowcount == 1

    async def save_action_plan_approval(
        self,
        plan: ActionPlan,
        subject: ApprovalSubject,
        approval: ApprovalRecord,
        authorization: ExecutionAuthorization,
    ) -> bool:
        return await self._write(
            self._save_action_plan_approval_sync,
            plan,
            subject,
            approval,
            authorization,
        )

    def _save_action_plan_approval_sync(
        self,
        plan: ActionPlan,
        subject: ApprovalSubject,
        approval: ApprovalRecord,
        authorization: ExecutionAuthorization,
    ) -> bool:
        with self._transaction() as connection:
            updated = connection.execute(
                """UPDATE action_plans SET status='approved', subject_json=?,
                approval_json=?, decided_at=?
                WHERE action_plan_id=? AND session_id=? AND plan_hash=?
                AND status='pending'""",
                (
                    subject.model_dump_json(),
                    approval.model_dump_json(),
                    _dump_datetime(approval.decided_at),
                    plan.plan_id,
                    plan.session_id,
                    plan.action_plan_hash,
                ),
            )
            if updated.rowcount != 1:
                return False
            connection.execute(
                """INSERT INTO authorizations(
                authorization_id, session_id, approval_id, action_plan_id,
                subject_digest, max_uses, used_count, expires_at, status,
                created_at, authorization_json
                ) VALUES (?,?,?,?,?,?,0,?,'active',?,?)""",
                (
                    authorization.authorization_id,
                    plan.session_id,
                    approval.approval_id,
                    plan.plan_id,
                    authorization.subject_digest,
                    authorization.max_uses,
                    _dump_datetime(authorization.expires_at),
                    _dump_datetime(authorization.issued_at),
                    authorization.model_dump_json(),
                ),
            )
            connection.execute(
                """UPDATE tool_calls SET approval_id=?, authorization_id=?,
                record_revision=record_revision+1
                WHERE session_id=? AND action_plan_id=? AND status='pending'""",
                (
                    approval.approval_id,
                    authorization.authorization_id,
                    plan.session_id,
                    plan.plan_id,
                ),
            )
            return True

    async def save_action_plan_denial(
        self, plan: ActionPlan, approval: ApprovalRecord
    ) -> bool:
        return await self._write(
            self._save_action_plan_denial_sync, plan, approval
        )

    def _save_action_plan_denial_sync(
        self, plan: ActionPlan, approval: ApprovalRecord
    ) -> bool:
        with self._transaction() as connection:
            result = connection.execute(
                """UPDATE action_plans SET status='denied', approval_json=?,
                decided_at=? WHERE action_plan_id=? AND session_id=?
                AND plan_hash=? AND status='pending'""",
                (
                    approval.model_dump_json(),
                    _dump_datetime(approval.decided_at),
                    plan.plan_id,
                    plan.session_id,
                    plan.action_plan_hash,
                ),
            )
            return result.rowcount == 1

    async def consume_action_authorization(
        self, plan: ActionPlan, authorization: ExecutionAuthorization
    ) -> bool:
        return await self._write(
            self._consume_action_authorization_sync, plan, authorization
        )

    def _consume_action_authorization_sync(
        self, plan: ActionPlan, authorization: ExecutionAuthorization
    ) -> bool:
        now = datetime.now(timezone.utc)
        with self._transaction() as connection:
            result = connection.execute(
                """UPDATE authorizations
                SET used_count=used_count+1, status='consumed'
                WHERE authorization_id=? AND session_id=? AND action_plan_id=?
                AND subject_digest=? AND status='active'
                AND used_count < max_uses AND expires_at > ?""",
                (
                    authorization.authorization_id,
                    plan.session_id,
                    plan.plan_id,
                    authorization.subject_digest,
                    _dump_datetime(now),
                ),
            )
            return result.rowcount == 1

    async def record_artifact(self, metadata: ArtifactMetadata) -> None:
        await self._write(self._record_artifact_sync, metadata)

    def _record_artifact_sync(self, metadata: ArtifactMetadata) -> None:
        with self._transaction() as connection:
            session = connection.execute(
                "SELECT 1 FROM sessions WHERE session_id=?",
                (metadata.session_id,),
            ).fetchone()
            if session is None:
                return
            connection.execute(
                """INSERT INTO artifacts(
                artifact_id, session_id, run_id, tool_call_part_id, media_type,
                byte_count, line_count, sha256, storage_key, redaction_class,
                created_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(artifact_id) DO UPDATE SET
                  run_id=excluded.run_id,
                  tool_call_part_id=excluded.tool_call_part_id""",
                (
                    metadata.artifact_id,
                    metadata.session_id,
                    metadata.run_id,
                    metadata.tool_call_part_id,
                    metadata.media_type,
                    metadata.byte_count,
                    metadata.line_count,
                    metadata.sha256,
                    metadata.storage_key,
                    metadata.redaction_class.value,
                    _dump_datetime(metadata.created_at),
                ),
            )

    async def list_artifacts(
        self, session_id: str
    ) -> tuple[ArtifactMetadata, ...]:
        return await self._read(self._list_artifacts_sync, session_id)

    def _list_artifacts_sync(
        self, session_id: str
    ) -> tuple[ArtifactMetadata, ...]:
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT * FROM artifacts WHERE session_id=?
                ORDER BY created_at, artifact_id""",
                (session_id,),
            ).fetchall()
        return tuple(_artifact_from_row(row) for row in rows)

    async def get_storage_usage(self, session_id: str) -> SessionStorageUsage:
        return await self._read(self._get_storage_usage_sync, session_id)

    def _get_storage_usage_sync(self, session_id: str) -> SessionStorageUsage:
        with self._connection() as connection:
            if connection.execute(
                "SELECT 1 FROM sessions WHERE session_id=?", (session_id,)
            ).fetchone() is None:
                raise KeyError(session_id)
            counts = {}
            for table, key in (
                ("runs", "run_count"),
                ("messages", "message_count"),
                ("tool_calls", "tool_call_count"),
                ("task_plans", "task_plan_count"),
                ("action_plans", "action_plan_count"),
                ("artifacts", "artifact_count"),
            ):
                row = connection.execute(
                    f"SELECT COUNT(*) AS count FROM {table} WHERE session_id=?",
                    (session_id,),
                ).fetchone()
                counts[key] = int(row["count"])
            artifact_bytes = connection.execute(
                "SELECT COALESCE(SUM(byte_count), 0) AS total FROM artifacts WHERE session_id=?",
                (session_id,),
            ).fetchone()
        return SessionStorageUsage(
            **counts, artifact_bytes=int(artifact_bytes["total"])
        )

    async def export_session_snapshot(
        self, session_id: str
    ) -> Mapping[str, Any] | None:
        return await self._read(self._export_session_snapshot_sync, session_id)

    def _export_session_snapshot_sync(
        self, session_id: str
    ) -> Mapping[str, Any] | None:
        with self._connection() as connection:
            session = connection.execute(
                "SELECT * FROM sessions WHERE session_id=?", (session_id,)
            ).fetchone()
            if session is None:
                return None
            result: dict[str, Any] = {
                "schema_version": 1,
                "session": _export_row(session),
            }
            for table in (
                "runs",
                "messages",
                "tool_calls",
                "task_plans",
                "action_plans",
                "authorizations",
                "reusable_grants",
                "artifacts",
            ):
                rows = connection.execute(
                    f"SELECT * FROM {table} WHERE session_id=? ORDER BY rowid",
                    (session_id,),
                ).fetchall()
                result[table] = [_export_row(row) for row in rows]
        return result

    async def prepare_session_cleanup(
        self, session_id: str, *, expected_revision: int
    ) -> tuple[str, ...] | None:
        return await self._write(
            self._prepare_session_cleanup_sync, session_id, expected_revision
        )

    def _prepare_session_cleanup_sync(
        self, session_id: str, expected_revision: int
    ) -> tuple[str, ...] | None:
        now = datetime.now(timezone.utc)
        with self._transaction() as connection:
            tombstone = connection.execute(
                """SELECT artifact_keys_json FROM cleanup_tombstones
                WHERE session_id=? AND completed_at IS NULL""",
                (session_id,),
            ).fetchone()
            if tombstone is not None:
                return tuple(json.loads(tombstone["artifact_keys_json"]))
            session = connection.execute(
                "SELECT revision FROM sessions WHERE session_id=?", (session_id,)
            ).fetchone()
            if session is None or session["revision"] != expected_revision:
                return None
            rows = connection.execute(
                "SELECT storage_key FROM artifacts WHERE session_id=? ORDER BY storage_key",
                (session_id,),
            ).fetchall()
            keys = tuple(row["storage_key"] for row in rows)
            connection.execute(
                """INSERT INTO cleanup_tombstones(
                session_id, artifact_keys_json, created_at, completed_at
                ) VALUES (?,?,?,NULL)""",
                (session_id, _dump_json(keys), _dump_datetime(now)),
            )
            connection.execute(
                """UPDATE sessions SET status='closed', revision=revision+1,
                updated_at=? WHERE session_id=? AND revision=?""",
                (_dump_datetime(now), session_id, expected_revision),
            )
            return keys

    async def finalize_session_cleanup(self, session_id: str) -> bool:
        return await self._write(self._finalize_session_cleanup_sync, session_id)

    def _finalize_session_cleanup_sync(self, session_id: str) -> bool:
        now = datetime.now(timezone.utc)
        with self._transaction() as connection:
            tombstone = connection.execute(
                """SELECT completed_at FROM cleanup_tombstones
                WHERE session_id=?""",
                (session_id,),
            ).fetchone()
            if tombstone is None:
                return False
            if tombstone["completed_at"] is not None:
                return True
            connection.execute(
                "DELETE FROM sessions WHERE session_id=?", (session_id,)
            )
            connection.execute(
                """UPDATE cleanup_tombstones SET completed_at=?
                WHERE session_id=? AND completed_at IS NULL""",
                (_dump_datetime(now), session_id),
            )
            return True

    async def get_task_plan(self, session_id: str, revision: int | None = None) -> TaskPlan | None:
        return await self._read(self._get_task_plan_sync, session_id, revision)

    def _get_task_plan_sync(self, session_id: str, revision: int | None) -> TaskPlan | None:
        query = "SELECT plan_json FROM task_plans WHERE session_id=?"
        values: tuple[Any, ...] = (session_id,)
        if revision is not None:
            query += " AND revision=?"
            values += (revision,)
        query += " ORDER BY revision DESC LIMIT 1"
        with self._connection() as connection:
            row = connection.execute(query, values).fetchone()
        return TaskPlan.model_validate_json(row["plan_json"]) if row else None

    async def get_task_plan_tool_call(
        self, session_id: str, plan_id: str, revision: int
    ) -> ToolCallRecord | None:
        return await self._read(
            self._get_task_plan_tool_call_sync,
            session_id,
            plan_id,
            revision,
        )

    def _get_task_plan_tool_call_sync(
        self, session_id: str, plan_id: str, revision: int
    ) -> ToolCallRecord | None:
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT * FROM tool_calls
                WHERE session_id=? AND task_plan_id=? AND task_plan_revision=?
                AND status='pending' AND dispatch_started=0
                ORDER BY created_at, part_id""",
                (session_id, plan_id, revision),
            ).fetchall()
        if len(rows) > 1:
            raise RuntimeError("TaskPlan is linked to multiple pending ToolCalls")
        return _tool_call_from_row(rows[0]) if rows else None

    async def decide_task_plan(
        self,
        session_id: str,
        revision: int,
        decision: TaskPlanDecision,
        *,
        expected_session_revision: int,
    ) -> TaskPlan | None:
        return await self._write(
            self._decide_task_plan_sync,
            session_id,
            revision,
            decision,
            expected_session_revision,
        )

    def _decide_task_plan_sync(
        self,
        session_id: str,
        revision: int,
        decision: TaskPlanDecision,
        expected_session_revision: int,
    ) -> TaskPlan | None:
        now = datetime.now(timezone.utc)
        with self._transaction() as connection:
            session = connection.execute(
                "SELECT revision, phase FROM sessions WHERE session_id=?", (session_id,)
            ).fetchone()
            if (
                session is None
                or session["revision"] != expected_session_revision
                or SessionPhase(session["phase"]) is not SessionPhase.AWAITING_PLAN_APPROVAL
            ):
                return None
            row = connection.execute(
                "SELECT * FROM task_plans WHERE session_id=? AND revision=? AND status='proposed'",
                (session_id, revision),
            ).fetchone()
            if row is None:
                return None
            linked = connection.execute(
                """SELECT * FROM tool_calls
                WHERE session_id=? AND task_plan_id=? AND task_plan_revision=?
                AND status='pending' AND dispatch_started=0""",
                (session_id, row["plan_id"], revision),
            ).fetchall()
            if len(linked) != 1:
                return None
            status, phase, session_status = {
                TaskPlanDecision.APPROVE: (TaskPlanStatus.APPROVED, SessionPhase.EXECUTING, SessionStatus.OPEN),
                TaskPlanDecision.DISCUSS: (TaskPlanStatus.SUPERSEDED, SessionPhase.PLANNING, SessionStatus.OPEN),
                TaskPlanDecision.REJECT: (TaskPlanStatus.REJECTED, SessionPhase.DISCUSSION, SessionStatus.CLOSED),
            }[decision]
            payload = json.loads(row["plan_json"])
            payload.update({"status": status.value, "decided_at": _dump_datetime(now)})
            connection.execute(
                "UPDATE task_plans SET status=?, plan_json=?, decided_at=? WHERE plan_id=?",
                (status.value, _dump_json(payload), _dump_datetime(now), row["plan_id"]),
            )
            connection.execute(
                "UPDATE sessions SET status=?, phase=?, revision=revision+1, updated_at=? "
                "WHERE session_id=? AND revision=?",
                (
                    session_status.value,
                    phase.value,
                    _dump_datetime(now),
                    session_id,
                    expected_session_revision,
                ),
            )
            if decision is not TaskPlanDecision.APPROVE:
                current = _tool_call_from_row(linked[0])
                replacement = current.transition(
                    ToolCallStatus.INTERRUPTED,
                    now=now,
                    error={
                        "code": "task_plan_not_approved",
                        "category": "permission",
                        "safe_message": "TaskPlan was not approved",
                        "retryable": decision is TaskPlanDecision.DISCUSS,
                    },
                )
                connection.execute(
                    """UPDATE tool_calls SET status=?, error_json=?, completed_at=?,
                    record_revision=? WHERE part_id=? AND status='pending'
                    AND record_revision=?""",
                    (
                        replacement.status.value,
                        _dump_optional_json(replacement.error),
                        _dump_datetime(now),
                        replacement.record_revision,
                        current.part_id,
                        current.record_revision,
                    ),
                )
        return TaskPlan.model_validate(payload)

    async def _read(self, function, *args):
        async with self._async_lock:
            return await asyncio.to_thread(self._locked_call, function, *args)

    async def _write(self, function, *args):
        async with self._async_lock:
            return await asyncio.to_thread(self._locked_call, function, *args)

    def _locked_call(self, function, *args):
        with self._thread_lock:
            return function(*args)

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=self._busy_timeout_ms / 1000)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute(f"PRAGMA busy_timeout = {self._busy_timeout_ms}")
        connection.execute("PRAGMA journal_mode = WAL")
        try:
            yield connection
        finally:
            connection.close()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
            except BaseException:
                connection.rollback()
                raise
            else:
                connection.commit()


def _dump_json(value: Any) -> str:
    if isinstance(value, Mapping):
        value = dict(value)
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _dump_optional_json(value: Any | None) -> str | None:
    return None if value is None else _dump_json(value)


def _dump_datetime(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _dump_optional_datetime(value: datetime | None) -> str | None:
    return None if value is None else _dump_datetime(value)


def _load_datetime(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(timezone.utc)


def _load_optional_datetime(value: str | None) -> datetime | None:
    return None if value is None else _load_datetime(value)


def _session_values(record: SessionRecord) -> tuple[Any, ...]:
    return (
        record.session_id,
        record.actor_id,
        record.environment_id,
        record.agent_id,
        record.agent_version,
        record.workflow_id,
        record.workflow_version,
        record.prompt_version,
        record.model_id,
        _dump_json(record.tool_names),
        record.policy_version,
        record.status.value,
        record.phase.value,
        record.mode.value,
        record.workspace_root,
        _dump_json(record.machine_scope),
        record.scope_revision,
        record.config_revision,
        record.revision,
        _dump_datetime(record.created_at),
        _dump_datetime(record.updated_at),
        _dump_datetime(record.expires_at),
        _dump_json(asdict(record.usage)),
    )


def _session_from_row(row: sqlite3.Row) -> SessionRecord:
    usage = SessionUsage(**json.loads(row["usage_json"]))
    return SessionRecord(
        session_id=row["session_id"], actor_id=row["actor_id"],
        environment_id=row["environment_id"], agent_id=row["agent_id"],
        agent_version=row["agent_version"], workflow_id=row["workflow_id"],
        workflow_version=row["workflow_version"], prompt_version=row["prompt_version"],
        model_id=row["model_id"], tool_names=tuple(json.loads(row["tool_names_json"])),
        policy_version=row["policy_version"], status=SessionStatus(row["status"]),
        phase=SessionPhase(row["phase"]), mode=SessionMode(row["mode"]),
        workspace_root=row["workspace_root"],
        machine_scope=tuple(json.loads(row["machine_scope_json"])),
        scope_revision=row["scope_revision"], config_revision=row["config_revision"],
        revision=row["revision"], created_at=_load_datetime(row["created_at"]),
        updated_at=_load_datetime(row["updated_at"]), expires_at=_load_datetime(row["expires_at"]),
        usage=usage,
    )


def _run_values(record: RunRecord) -> tuple[Any, ...]:
    return (
        record.run_id, record.session_id, record.trigger, record.status.value,
        record.model_id, _dump_json(record.agent_snapshot),
        _dump_json(record.workflow_snapshot), _dump_json(record.prompt_snapshot),
        _dump_json(record.toolset_snapshot), _dump_json(record.policy_snapshot),
        _dump_optional_datetime(record.started_at),
        _dump_optional_datetime(record.completed_at), record.cancel_reason,
        record.input_tokens, record.output_tokens, record.cached_tokens,
        record.llm_latency_ms, record.tool_latency_ms, record.estimated_cost,
        record.llm_calls, record.tool_calls,
    )


def _run_from_row(row: sqlite3.Row) -> RunRecord:
    return RunRecord(
        run_id=row["run_id"],
        session_id=row["session_id"],
        trigger=row["trigger"],
        status=RunStatus(row["status"]),
        model_id=row["model_id"],
        agent_snapshot=json.loads(row["agent_snapshot_json"]),
        workflow_snapshot=json.loads(row["workflow_snapshot_json"]),
        prompt_snapshot=json.loads(row["prompt_snapshot_json"]),
        toolset_snapshot=json.loads(row["toolset_snapshot_json"]),
        policy_snapshot=json.loads(row["policy_snapshot_json"]),
        started_at=_load_optional_datetime(row["started_at"]),
        completed_at=_load_optional_datetime(row["completed_at"]),
        cancel_reason=row["cancel_reason"],
        llm_calls=row["llm_calls"],
        tool_calls=row["tool_calls"],
        input_tokens=row["input_tokens"],
        output_tokens=row["output_tokens"],
        cached_tokens=row["cached_tokens"],
        llm_latency_ms=row["llm_latency_ms"],
        tool_latency_ms=row["tool_latency_ms"],
        estimated_cost=row["estimated_cost"],
    )


def _message_values(record: MessageRecord) -> tuple[Any, ...]:
    return (
        record.message_id, record.session_id, record.run_id, record.sequence,
        record.role.value, record.kind.value, record.content, _dump_json(record.protocol),
        record.coverage_start_message_id, record.coverage_end_message_id,
        record.tail_start_message_id, _dump_datetime(record.created_at),
    )


def _message_from_row(row: sqlite3.Row) -> MessageRecord:
    return MessageRecord(
        message_id=row["message_id"], session_id=row["session_id"], run_id=row["run_id"],
        sequence=row["sequence"], role=MessageRole(row["role"]), kind=MessageKind(row["kind"]),
        content=row["content"], protocol=json.loads(row["protocol_json"]),
        coverage_start_message_id=row["coverage_start_message_id"],
        coverage_end_message_id=row["coverage_end_message_id"],
        tail_start_message_id=row["tail_start_message_id"], created_at=_load_datetime(row["created_at"]),
    )


def _tool_call_values(record: ToolCallRecord) -> tuple[Any, ...]:
    return (
        record.part_id, record.session_id, record.source_run_id, record.source_message_id,
        record.source_call_id, record.tool_name, _dump_json(record.arguments),
        record.arguments_digest, record.status.value, record.effect_kind,
        int(record.dispatch_started), record.operation_run_id, record.operation_call_id,
        record.task_plan_id, record.task_plan_revision, record.action_plan_id,
        record.action_plan_hash, record.approval_id, record.authorization_id, record.grant_id,
        _dump_optional_json(record.result), _dump_optional_json(record.error),
        _dump_json(record.artifact_ids), _dump_datetime(record.created_at),
        _dump_optional_datetime(record.started_at), _dump_optional_datetime(record.completed_at),
        record.record_revision,
    )


def _tool_call_from_row(row: sqlite3.Row) -> ToolCallRecord:
    return ToolCallRecord(
        part_id=row["part_id"], session_id=row["session_id"], source_run_id=row["source_run_id"],
        source_message_id=row["source_message_id"], source_call_id=row["source_call_id"],
        tool_name=row["tool_name"], arguments=json.loads(row["arguments_json"]),
        arguments_digest=row["arguments_digest"], status=ToolCallStatus(row["status"]),
        effect_kind=row["effect_kind"], dispatch_started=bool(row["dispatch_started"]),
        operation_run_id=row["operation_run_id"], operation_call_id=row["operation_call_id"],
        task_plan_id=row["task_plan_id"], task_plan_revision=row["task_plan_revision"],
        action_plan_id=row["action_plan_id"], action_plan_hash=row["action_plan_hash"],
        approval_id=row["approval_id"], authorization_id=row["authorization_id"],
        grant_id=row["grant_id"],
        result=(json.loads(row["result_json"]) if row["result_json"] else None),
        error=(json.loads(row["error_json"]) if row["error_json"] else None),
        artifact_ids=tuple(json.loads(row["artifact_ids_json"])),
        created_at=_load_datetime(row["created_at"]), started_at=_load_optional_datetime(row["started_at"]),
        completed_at=_load_optional_datetime(row["completed_at"]), record_revision=row["record_revision"],
    )


def _artifact_from_row(row: sqlite3.Row) -> ArtifactMetadata:
    return ArtifactMetadata(
        artifact_id=row["artifact_id"],
        session_id=row["session_id"],
        run_id=row["run_id"],
        tool_call_part_id=row["tool_call_part_id"],
        media_type=row["media_type"],
        byte_count=row["byte_count"],
        line_count=row["line_count"],
        sha256=row["sha256"],
        storage_key=row["storage_key"],
        redaction_class=RedactionClass(row["redaction_class"]),
        created_at=_load_datetime(row["created_at"]),
    )


def _export_row(row: sqlite3.Row) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key in row.keys():
        value = row[key]
        if key.endswith("_json") and value is not None:
            result[key.removesuffix("_json")] = json.loads(value)
        else:
            result[key] = value
    return result
