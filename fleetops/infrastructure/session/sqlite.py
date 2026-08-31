"""SQLite implementation of the authoritative FleetOps Session Store."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from collections.abc import Mapping
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import shutil
from threading import RLock
from typing import Any, Iterator
from uuid import uuid4


from fleetops.application.ports.artifact import ArtifactMetadata, RedactionClass
from fleetops.infrastructure.attachments.models import AttachmentRecord, AttachmentState

from fleetops.agents.fleetops.session_store import (
    MessageKind,
    MessageRecord,
    MessageRole,
    ContextCompactionRecord,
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
from fleetops.agents.fleetops.plan import (
    PersistedTaskRecord,
    UpdateTaskRecordInput,
)
from fleetops.agents.fleetops.tool_calls import (
    DispatchPhase,
    TERMINAL_TOOL_CALL_STATUSES,
    ToolCallRecord,
    ToolCallStatus,
    require_tool_call_transition,
)
from fleetops.application.services.interaction_service import InteractionRequest, InteractionStatus
from fleetops.application.services.prepared_action_service import (
    GovernanceDecision,
    PreparedAction,
    ReusableGrant,
    SingleUseAuthorization,
)
from fleetops.application.services.verification_service import VerificationFact
from fleetops.application.services.skill_service import (
    SkillImport,
    SkillLoad,
    SkillPackage,
    SkillSnapshot,
)
from fleetops.tools.core.types import ToolReceipt
from fleetops.domain.project import (
    ProjectDeletionResult,
    ProjectRecord,
    ProjectStatus,
)
from fleetops.domain.machine import CredentialRef
from fleetops.domain.managed_host import (
    ManagedHostGroupRecord,
    ManagedHostRecord,
    ProjectServerScopeRecord,
    SessionServerScopeRecord,
)
from fleetops.application.managed_host_contracts import (
    HostKeyFingerprint,
    HostKeyStatus,
    HostReachability,
    ManagedHostStatus,
)
from fleetops.agent_runtime.events import RuntimeEvent, RuntimeEventDelivery, RuntimeEventType
from fleetops.context.working_summary import SessionWorkingSummary


SCHEMA_VERSION = 22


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
        version = self._schema_version_sync()
        if 0 < version < SCHEMA_VERSION:
            self.create_migration_backup()
        with self._thread_lock, self._connection() as connection:
            # SQLite requires foreign keys to be disabled while rebuilding a
            # referenced table. Every migration is then checked before this
            # connection can serve normal reads or writes again.
            connection.execute("PRAGMA foreign_keys = OFF")
            connection.execute("BEGIN IMMEDIATE")
            try:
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
                self._migration_6,
                self._migration_7,
                self._migration_8,
                self._migration_9,
                self._migration_10,
                self._migration_11,
                    self._migration_12,
                    self._migration_13,
                    self._migration_14,
                    self._migration_15,
                    self._migration_16,
                    self._migration_17,
                    self._migration_18,
                    self._migration_19,
                    self._migration_20,
                    self._migration_21,
                    self._migration_22,
                )
                for next_version in range(version + 1, SCHEMA_VERSION + 1):
                    migrations[next_version - 1](connection)
                    connection.execute(
                        "INSERT INTO schema_meta(version, applied_at) VALUES (?, ?)",
                        (next_version, _dump_datetime(datetime.now(timezone.utc))),
                    )
                self._ensure_phase6_tables(connection)
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
            finally:
                connection.execute("PRAGMA foreign_keys = ON")
            invalid = connection.execute("PRAGMA foreign_key_check").fetchone()
            if invalid is not None:
                raise SessionStoreSchemaError("foreign key validation failed after migration")

    @staticmethod
    def _ensure_phase6_tables(connection: sqlite3.Connection) -> None:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS receipts (
                receipt_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
                prepared_action_id TEXT NOT NULL REFERENCES prepared_actions(action_id) ON DELETE CASCADE,
                prepared_action_hash TEXT NOT NULL,
                source_call_id TEXT NOT NULL,
                dispatch_token TEXT NOT NULL,
                receipt_json TEXT NOT NULL,
                committed_at TEXT NOT NULL,
                UNIQUE(session_id, source_call_id),
                UNIQUE(session_id, dispatch_token)
            );
            """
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
                usage_reported INTEGER NOT NULL DEFAULT 0,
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

    @staticmethod
    def _migration_6(connection: sqlite3.Connection) -> None:
        SQLiteSessionStore._validate_v5_for_migration(connection)
        connection.executescript(
            """
            ALTER TABLE task_plans RENAME TO legacy_task_plans;
            ALTER TABLE action_plans RENAME TO legacy_action_plans;

            ALTER TABLE tool_calls ADD COLUMN root_user_message_id TEXT;
            ALTER TABLE tool_calls ADD COLUMN dispatch_phase TEXT;
            ALTER TABLE tool_calls ADD COLUMN dispatch_token TEXT;
            ALTER TABLE tool_calls ADD COLUMN prepared_action_id TEXT;
            ALTER TABLE tool_calls ADD COLUMN prepared_action_hash TEXT;
            ALTER TABLE tool_calls ADD COLUMN interaction_id TEXT;
            ALTER TABLE tool_calls ADD COLUMN receipt_id TEXT;
            ALTER TABLE tool_calls ADD COLUMN verification_fact_ids_json TEXT;

            CREATE TABLE prepared_actions (
                action_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
                source_call_id TEXT NOT NULL,
                action_hash TEXT NOT NULL,
                status TEXT NOT NULL,
                action_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(session_id, source_call_id),
                UNIQUE(session_id, action_hash)
            );
            CREATE TABLE governance_decisions (
                decision_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
                prepared_action_id TEXT NOT NULL REFERENCES prepared_actions(action_id) ON DELETE CASCADE,
                prepared_action_hash TEXT NOT NULL,
                disposition TEXT NOT NULL,
                decision_json TEXT NOT NULL,
                evaluated_at TEXT NOT NULL
            );
            CREATE TABLE interactions (
                interaction_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
                source_call_id TEXT,
                prepared_action_id TEXT REFERENCES prepared_actions(action_id) ON DELETE CASCADE,
                prepared_action_hash TEXT,
                kind TEXT NOT NULL,
                status TEXT NOT NULL,
                interaction_json TEXT NOT NULL,
                expires_at TEXT,
                record_revision INTEGER NOT NULL CHECK(record_revision >= 1)
            );
            CREATE UNIQUE INDEX one_pending_interaction_per_session
                ON interactions(session_id) WHERE status='pending';
            CREATE TABLE verification_facts (
                fact_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
                prepared_action_id TEXT NOT NULL REFERENCES prepared_actions(action_id) ON DELETE CASCADE,
                prepared_action_hash TEXT NOT NULL,
                source_call_id TEXT NOT NULL,
                disposition TEXT NOT NULL,
                fact_json TEXT NOT NULL,
                observed_at TEXT NOT NULL
            );
            CREATE TABLE receipts (
                receipt_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
                prepared_action_id TEXT NOT NULL REFERENCES prepared_actions(action_id) ON DELETE CASCADE,
                prepared_action_hash TEXT NOT NULL,
                source_call_id TEXT NOT NULL,
                dispatch_token TEXT NOT NULL,
                receipt_json TEXT NOT NULL,
                committed_at TEXT NOT NULL,
                UNIQUE(session_id, source_call_id),
                UNIQUE(session_id, dispatch_token)
            );
            CREATE TABLE task_records (
                task_record_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
                root_user_message_id TEXT NOT NULL,
                revision INTEGER NOT NULL CHECK(revision >= 1),
                record_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(session_id, root_user_message_id, revision)
            );

            UPDATE tool_calls SET
                root_user_message_id=source_message_id,
                status=CASE
                    WHEN status='running' AND dispatch_started=1 AND effect_kind NOT IN ('none','read') THEN 'unknown'
                    WHEN status IN ('pending','running') THEN 'interrupted'
                    WHEN status='completed' THEN 'succeeded'
                    WHEN status='error' THEN 'failed'
                    ELSE status
                END,
                dispatch_phase=CASE
                    WHEN dispatch_started=1 THEN 'adapter_started' ELSE 'not_claimed' END,
                dispatch_token=CASE
                    WHEN dispatch_started=1 THEN 'migration-' || part_id ELSE NULL END,
                verification_fact_ids_json='[]',
                error_json=CASE
                    WHEN status='pending' AND task_plan_id IS NOT NULL THEN
                        '{"code":"migration_task_plan_retired","safe_message":"Legacy TaskPlan authorization was retired during migration"}'
                    WHEN status IN ('pending','running') THEN
                        '{"code":"migration_incomplete_call","safe_message":"Incomplete legacy call was closed during migration"}'
                    ELSE error_json
                END,
                completed_at=CASE
                    WHEN status IN ('pending','running') THEN CURRENT_TIMESTAMP ELSE completed_at END,
                record_revision=record_revision + CASE
                    WHEN status IN ('pending','running') THEN 1 ELSE 0 END;

            UPDATE authorizations
            SET status='revoked'
            WHERE status IN ('active','consumed');
            UPDATE reusable_grants
            SET status='revoked', revoked_at=COALESCE(revoked_at, CURRENT_TIMESTAMP)
            WHERE status!='revoked';
            UPDATE sessions
            SET phase='discussion', status=CASE WHEN status='running' THEN 'open' ELSE status END,
                revision=revision+1, updated_at=CURRENT_TIMESTAMP
            WHERE phase IN ('awaiting_plan_approval','awaiting_effect_approval') OR status='running';
            """
        )

    @staticmethod
    def _migration_7(connection: sqlite3.Connection) -> None:
        columns = {
            str(row["name"])
            for row in connection.execute("PRAGMA table_info(runs)").fetchall()
        }
        if "usage_reported" not in columns:
            connection.execute(
                "ALTER TABLE runs ADD COLUMN usage_reported INTEGER NOT NULL DEFAULT 0"
            )

    @staticmethod
    def _migration_8(connection: sqlite3.Connection) -> None:
        connection.executescript(
            """
            CREATE TABLE skill_packages (
                skill_id TEXT PRIMARY KEY,
                content_sha256 TEXT NOT NULL UNIQUE,
                archive_sha256 TEXT NOT NULL,
                display_name TEXT NOT NULL,
                description TEXT NOT NULL,
                version TEXT,
                manifest_json TEXT NOT NULL,
                metadata_warning_codes_json TEXT NOT NULL,
                files_json TEXT NOT NULL,
                revision INTEGER NOT NULL CHECK(revision >= 1),
                installed_at TEXT NOT NULL,
                retired_at TEXT
            );
            CREATE TABLE skill_imports (
                import_id TEXT PRIMARY KEY,
                archive_sha256 TEXT,
                state TEXT NOT NULL,
                preview_json TEXT,
                warning_codes_json TEXT NOT NULL,
                error_code TEXT,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                confirmed_at TEXT,
                skill_id TEXT REFERENCES skill_packages(skill_id)
            );
            CREATE TABLE skill_enablements (
                skill_id TEXT NOT NULL REFERENCES skill_packages(skill_id),
                scope_kind TEXT NOT NULL CHECK(scope_kind IN ('global','workspace')),
                scope_key TEXT NOT NULL,
                workspace_root TEXT,
                enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
                revision INTEGER NOT NULL CHECK(revision >= 1),
                updated_at TEXT NOT NULL,
                reason TEXT,
                PRIMARY KEY(skill_id, scope_kind, scope_key),
                CHECK((scope_kind='global' AND scope_key='__global__' AND workspace_root IS NULL)
                   OR (scope_kind='workspace' AND workspace_root IS NOT NULL))
            );
            CREATE TABLE run_skill_snapshots (
                run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                skill_id TEXT NOT NULL REFERENCES skill_packages(skill_id),
                content_sha256 TEXT NOT NULL,
                display_name TEXT NOT NULL,
                version TEXT,
                description TEXT NOT NULL,
                scope_kind TEXT NOT NULL,
                workspace_root TEXT,
                selected_by_user INTEGER NOT NULL CHECK(selected_by_user IN (0,1)),
                catalog_position INTEGER NOT NULL,
                PRIMARY KEY(run_id, skill_id)
            );
            CREATE TABLE run_skill_loads (
                load_id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                skill_id TEXT NOT NULL REFERENCES skill_packages(skill_id),
                content_sha256 TEXT NOT NULL,
                resource_kind TEXT NOT NULL CHECK(resource_kind IN ('skill','reference')),
                reference_path TEXT,
                source_call_id TEXT NOT NULL,
                loaded_at TEXT NOT NULL,
                CHECK((resource_kind='skill' AND reference_path IS NULL)
                   OR (resource_kind='reference' AND reference_path IS NOT NULL))
            );
            CREATE INDEX idx_skill_imports_expiry ON skill_imports(state, expires_at);
            CREATE INDEX idx_run_skill_loads_run ON run_skill_loads(run_id, loaded_at, load_id);
            """
        )

    @staticmethod
    def _migration_9(connection: sqlite3.Connection) -> None:
        connection.executescript(
            """
            CREATE TABLE session_continuations (
                new_session_id TEXT PRIMARY KEY REFERENCES sessions(session_id) ON DELETE CASCADE,
                source_session_id TEXT NOT NULL REFERENCES sessions(session_id),
                created_at TEXT NOT NULL
            );
            CREATE INDEX idx_session_continuations_source
                ON session_continuations(source_session_id, created_at, new_session_id);
            """
        )

    @staticmethod
    def _migration_10(connection: sqlite3.Connection) -> None:
        """Phase 8.2-A managed attachment facts and idempotency ledger."""
        connection.executescript(
            """
            CREATE TABLE attachment_blobs (
                sha256 TEXT PRIMARY KEY,
                byte_count INTEGER NOT NULL CHECK(byte_count >= 0),
                storage_key TEXT NOT NULL UNIQUE,
                reference_count INTEGER NOT NULL DEFAULT 0 CHECK(reference_count >= 0),
                created_at TEXT NOT NULL,
                delete_pending_at TEXT
            );
            CREATE TABLE attachments (
                attachment_id TEXT PRIMARY KEY,
                actor_id TEXT NOT NULL,
                draft_id TEXT,
                session_id TEXT,
                state TEXT NOT NULL CHECK(state IN ('staged','claimed','expired','deleted')),
                display_name TEXT NOT NULL,
                declared_media_type TEXT,
                sniffed_media_type TEXT NOT NULL,
                byte_count INTEGER NOT NULL CHECK(byte_count >= 0),
                blob_sha256 TEXT NOT NULL REFERENCES attachment_blobs(sha256),
                created_at TEXT NOT NULL,
                expires_at TEXT,
                claimed_at TEXT,
                source TEXT NOT NULL,
                idempotency_key TEXT,
                CHECK ((draft_id IS NULL) OR (session_id IS NULL)),
                UNIQUE(actor_id, draft_id, idempotency_key)
            );
            CREATE INDEX idx_attachments_owner_state
                ON attachments(actor_id, state, expires_at);
            CREATE INDEX idx_attachments_blob ON attachments(blob_sha256);
            CREATE TABLE attachment_uploads (
                actor_id TEXT NOT NULL,
                draft_id TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                attachment_id TEXT,
                request_fingerprint TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('processing','succeeded')),
                created_at TEXT NOT NULL,
                PRIMARY KEY(actor_id, draft_id, idempotency_key)
            );
            CREATE TABLE message_attachments (
                message_id TEXT NOT NULL REFERENCES messages(message_id) ON DELETE CASCADE,
                attachment_id TEXT NOT NULL REFERENCES attachments(attachment_id),
                session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
                run_id TEXT REFERENCES runs(run_id) ON DELETE SET NULL,
                ordinal INTEGER NOT NULL CHECK(ordinal >= 0),
                created_at TEXT NOT NULL,
                PRIMARY KEY(message_id, attachment_id),
                UNIQUE(message_id, ordinal)
            );
            CREATE TABLE attachment_derivatives (
                derivative_id TEXT PRIMARY KEY,
                attachment_id TEXT NOT NULL REFERENCES attachments(attachment_id) ON DELETE CASCADE,
                handler_id TEXT NOT NULL,
                handler_version TEXT NOT NULL,
                kind TEXT NOT NULL,
                blob_sha256 TEXT REFERENCES attachment_blobs(sha256),
                created_at TEXT NOT NULL
            );
            CREATE TABLE run_attachment_snapshots (
                run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                attachment_id TEXT NOT NULL REFERENCES attachments(attachment_id),
                sha256 TEXT NOT NULL,
                media_type TEXT NOT NULL,
                resolver_plan TEXT NOT NULL,
                model_capability_snapshot TEXT NOT NULL,
                PRIMARY KEY(run_id, attachment_id)
            );
            """
        )

    @staticmethod
    def _validate_v5_for_migration(connection: sqlite3.Connection) -> None:
        duplicate = connection.execute(
            """SELECT session_id, source_call_id, COUNT(*) AS count
            FROM tool_calls GROUP BY session_id, source_call_id HAVING count > 1 LIMIT 1"""
        ).fetchone()
        if duplicate is not None:
            raise SessionStoreSchemaError("v5 contains duplicate ToolCall identity")
        missing = connection.execute(
            """SELECT tc.part_id FROM tool_calls AS tc
            LEFT JOIN action_plans AS ap ON ap.action_plan_id=tc.action_plan_id
            WHERE tc.action_plan_id IS NOT NULL AND ap.action_plan_id IS NULL LIMIT 1"""
        ).fetchone()
        if missing is not None:
            raise SessionStoreSchemaError("v5 ToolCall references a missing ActionPlan")
        for row in connection.execute("SELECT plan_json FROM action_plans"):
            try:
                value = json.loads(row["plan_json"])
            except (TypeError, json.JSONDecodeError) as exc:
                raise SessionStoreSchemaError("v5 ActionPlan JSON is invalid") from exc
            if not isinstance(value, dict):
                raise SessionStoreSchemaError("v5 ActionPlan JSON must be an object")

    def create_migration_backup(self, destination: Path | None = None) -> Path:
        version = self._schema_version_sync()
        if version <= 0:
            raise SessionStoreSchemaError("cannot back up an uninitialized database")
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        target = destination or self.path.with_name(
            f"{self.path.name}.schema-v{version}.{timestamp}.backup"
        )
        target = Path(target).expanduser().resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as source, sqlite3.connect(target) as backup:
            source.backup(backup)
        return target

    def restore_migration_backup(self, backup: Path) -> None:
        source = Path(backup).expanduser().resolve()
        if not source.is_file():
            raise FileNotFoundError(source)
        if source == self.path:
            raise ValueError("backup and active database paths must differ")
        temporary = self.path.with_suffix(self.path.suffix + ".restore")
        with sqlite3.connect(source) as backup, sqlite3.connect(temporary) as target:
            backup.backup(target)
        shutil.move(str(temporary), str(self.path))

    def _schema_version_sync(self) -> int:
        if not self.path.exists():
            return 0
        with sqlite3.connect(self.path) as connection:
            row = connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_meta'"
            ).fetchone()
            if row is None:
                return 0
            value = connection.execute("SELECT MAX(version) FROM schema_meta").fetchone()[0]
            return int(value or 0)

    async def create_session(self, record: SessionRecord) -> None:
        await self._write(self._create_session_sync, record)

    def _create_session_sync(self, record: SessionRecord) -> None:
        with self._transaction() as connection:
            connection.execute(
                "INSERT INTO sessions "
                "(session_id, actor_id, environment_id, agent_id, agent_version, workflow_id, "
                "workflow_version, prompt_version, model_id, tool_names_json, policy_version, "
                "status, phase, mode, workspace_root, machine_scope_json, scope_revision, "
                "config_revision, revision, created_at, updated_at, expires_at, usage_json, project_id, "
                "disabled_plugin_ids_json,compaction_failure_count,auto_compaction_circuit_open) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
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
                """UPDATE sessions SET agent_id=?, agent_version=?, workflow_id=?,
                workflow_version=?, prompt_version=?, model_id=?, tool_names_json=?,
                policy_version=?, status=?, phase=?, mode=?, machine_scope_json=?,
                scope_revision=?, config_revision=?, revision=?, created_at=?, updated_at=?,
                expires_at=?, usage_json=?, disabled_plugin_ids_json=?,
                compaction_failure_count=?, auto_compaction_circuit_open=?
                WHERE session_id=? AND revision=? AND actor_id=? AND environment_id=?
                AND project_id=? AND workspace_root=?""",
                (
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
                    _dump_json(record.machine_scope),
                    record.scope_revision,
                    record.config_revision,
                    record.revision,
                    _dump_datetime(record.created_at),
                    _dump_datetime(record.updated_at),
                    _dump_datetime(record.expires_at),
                    _dump_json(asdict(record.usage)),
                    _dump_json(record.disabled_plugin_ids),
                    record.compaction_failure_count,
                    int(record.auto_compaction_circuit_open),
                    record.session_id,
                    expected_revision,
                    record.actor_id,
                    record.environment_id,
                    record.project_id,
                    record.workspace_root,
                ),
            )
            return result.rowcount == 1

    async def reopen_expired_session(
        self,
        session_id: str,
        *,
        actor_id: str,
        expected_revision: int,
        now: datetime,
        expires_at: datetime,
    ) -> SessionRecord | None:
        return await self._write(
            self._reopen_expired_session_sync,
            session_id,
            actor_id,
            expected_revision,
            now,
            expires_at,
        )

    def _reopen_expired_session_sync(
        self,
        session_id: str,
        actor_id: str,
        expected_revision: int,
        now: datetime,
        expires_at: datetime,
    ) -> SessionRecord | None:
        """Reopen an expired conversation without changing its authority facts."""

        with self._transaction() as connection:
            row = connection.execute(
                "SELECT * FROM sessions WHERE session_id=?", (session_id,)
            ).fetchone()
            if (
                row is None
                or row["actor_id"] != actor_id
                or row["status"] != SessionStatus.EXPIRED.value
                or int(row["revision"]) != expected_revision
            ):
                return None
            result = connection.execute(
                """UPDATE sessions SET status='open', revision=revision+1,
                updated_at=?, expires_at=?
                WHERE session_id=? AND status='expired' AND revision=?""",
                (_dump_datetime(now), _dump_datetime(expires_at), session_id, expected_revision),
            )
            if result.rowcount != 1:
                raise sqlite3.IntegrityError("expired Session reopen CAS failed")
            updated = connection.execute(
                "SELECT * FROM sessions WHERE session_id=?", (session_id,)
            ).fetchone()
        return _session_from_row(updated) if updated is not None else None

    async def claim_run(self, record: RunRecord, *, expected_session_revision: int) -> bool:
        return await self._write(self._claim_run_sync, record, expected_session_revision)

    def _claim_run_sync(self, record: RunRecord, expected_revision: int) -> bool:
        if record.status not in {RunStatus.PENDING, RunStatus.RUNNING}:
            raise ValueError("claimed Run must be pending or running")
        with self._transaction() as connection:
            session = connection.execute(
                "SELECT revision, status, actor_id FROM sessions WHERE session_id=?", (record.session_id,)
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
                    tool_latency_ms, estimated_cost, llm_calls, tool_calls,
                    usage_reported
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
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

    async def claim_run_with_skill_snapshot(
        self,
        record: RunRecord,
        *,
        expected_session_revision: int,
        user_message: MessageRecord | None,
        project_id: str,
        selected_skill_ids: tuple[str, ...] = (),
        attachment_ids: tuple[str, ...] = (),
        actor_id: str | None = None,
    ) -> bool:
        return await self._write(
            self._claim_run_with_skill_snapshot_sync,
            record,
            expected_session_revision,
            user_message,
            project_id,
            selected_skill_ids,
            attachment_ids,
            actor_id,
        )

    def _claim_run_with_skill_snapshot_sync(
        self,
        record: RunRecord,
        expected_session_revision: int,
        user_message: MessageRecord | None,
        project_id: str,
        selected_skill_ids: tuple[str, ...],
        attachment_ids: tuple[str, ...],
        actor_id: str | None,
    ) -> bool:
        if record.status not in {RunStatus.PENDING, RunStatus.RUNNING}:
            raise ValueError("claimed Run must be pending or running")
        if len(selected_skill_ids) > 5:
            raise ValueError("selected_skill_limit_exceeded")
        if len(set(selected_skill_ids)) != len(selected_skill_ids):
            raise ValueError("selected_skill_invalid")
        with self._transaction() as connection:
            session = connection.execute(
                "SELECT revision, status FROM sessions WHERE session_id=?", (record.session_id,)
            ).fetchone()
            if session is None or session["revision"] != expected_session_revision:
                return False
            if len(attachment_ids) != len(set(attachment_ids)) or len(attachment_ids) > 4:
                return False
            if attachment_ids:
                owner = actor_id or str(session["actor_id"])
                placeholders = ",".join("?" for _ in attachment_ids)
                rows = connection.execute(
                    f"SELECT attachment_id FROM attachments WHERE attachment_id IN ({placeholders}) "
                    "AND actor_id=? AND state='staged' AND (expires_at IS NULL OR expires_at>?)",
                    (*attachment_ids, owner, _dump_datetime(datetime.now(timezone.utc))),
                ).fetchall()
                if {str(row["attachment_id"]) for row in rows} != set(attachment_ids):
                    return False
            try:
                connection.execute(
                    """INSERT INTO runs(
                    run_id, session_id, trigger, status, model_id,
                    agent_snapshot_json, workflow_snapshot_json,
                    prompt_snapshot_json, toolset_snapshot_json,
                    policy_snapshot_json, started_at, completed_at, cancel_reason,
                    input_tokens, output_tokens, cached_tokens, llm_latency_ms,
                    tool_latency_ms, estimated_cost, llm_calls, tool_calls,
                    usage_reported
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    _run_values(record),
                )
            except sqlite3.IntegrityError as exc:
                if "one_active_run_per_session" in str(exc) or "UNIQUE" in str(exc):
                    return False
                raise
            if user_message is not None:
                if user_message.session_id != record.session_id or user_message.run_id != record.run_id:
                    raise ValueError("user message must belong to claimed Run")
                connection.execute(
                    "INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    _message_values(user_message),
                )
                for ordinal, attachment_id in enumerate(attachment_ids):
                    connection.execute(
                        """UPDATE attachments SET state='claimed', session_id=?, draft_id=NULL,
                        claimed_at=? WHERE attachment_id=? AND state='staged'""",
                        (record.session_id, _dump_datetime(datetime.now(timezone.utc)), attachment_id),
                    )
                    connection.execute(
                        """INSERT INTO message_attachments(
                        message_id, attachment_id, session_id, run_id, ordinal, created_at
                        ) VALUES (?,?,?,?,?,?)""",
                        (user_message.message_id, attachment_id, record.session_id, record.run_id,
                         ordinal, _dump_datetime(datetime.now(timezone.utc))),
                    )
                    connection.execute(
                        """INSERT INTO run_attachment_snapshots(
                        run_id, attachment_id, sha256, media_type, resolver_plan,
                        model_capability_snapshot
                        ) SELECT ?, a.attachment_id, a.blob_sha256, a.sniffed_media_type,
                        'pending', ? FROM attachments a WHERE a.attachment_id=?""",
                        (record.run_id, _dump_json({"model_id": record.model_id}), attachment_id),
                    )
            snapshots: list[dict[str, Any]]
            if user_message is None:
                # Approval continuations preserve the previous frozen catalog;
                # a later enablement cannot rewrite an in-flight conversation.
                rows = connection.execute(
                    """SELECT rss.* FROM run_skill_snapshots AS rss
                    JOIN runs AS prior ON prior.run_id=rss.run_id
                    WHERE prior.session_id=? AND prior.run_id != ?
                    ORDER BY prior.started_at DESC, rss.catalog_position, rss.skill_id""",
                    (record.session_id, record.run_id),
                ).fetchall()
                snapshots = [dict(row) for row in rows]
                if snapshots:
                    newest_run = rows[0]["run_id"]
                    snapshots = [item for item in snapshots if item["run_id"] == newest_run]
            else:
                snapshots = self._effective_skill_catalog_sync(connection, project_id)
                visible = {str(item["skill_id"]) for item in snapshots}
                if any(item not in visible for item in selected_skill_ids):
                    raise ValueError("selected_skill_invalid")
                selected = set(selected_skill_ids)
                snapshots.sort(key=lambda item: (
                    str(item["skill_id"]) not in selected,
                    str(item["display_name"]).casefold(), str(item["skill_id"])
                ))
                for position, item in enumerate(snapshots, start=1):
                    item["selected_by_user"] = int(item["skill_id"] in selected)
                    item["catalog_position"] = position
            for item in snapshots:
                connection.execute(
                    """INSERT INTO run_skill_snapshots(
                    run_id, skill_id, content_sha256, display_name, version, description,
                    scope_kind, project_id, selected_by_user, catalog_position
                    ) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (
                        record.run_id, item["skill_id"], item["content_sha256"],
                        item["display_name"], item["version"], item["description"],
                        item["scope_kind"], item["project_id"],
                        int(item["selected_by_user"]), int(item["catalog_position"]),
                    ),
                )
            connection.execute(
                "UPDATE sessions SET status='running', revision=revision+1, updated_at=? "
                "WHERE session_id=? AND revision=?",
                (_dump_datetime(datetime.now(timezone.utc)), record.session_id, expected_session_revision),
            )
            return True

    @staticmethod
    def _effective_skill_catalog_sync(
        connection: sqlite3.Connection, project_id: str
    ) -> list[dict[str, Any]]:
        rows = connection.execute(
            """SELECT p.skill_id, p.content_sha256, p.display_name, p.version, p.description,
            CASE WHEN pr.skill_id IS NOT NULL THEN pr.enabled
                 WHEN g.skill_id IS NOT NULL THEN g.enabled ELSE 0 END AS effective_enabled,
            CASE WHEN pr.skill_id IS NOT NULL THEN pr.scope_kind
                 WHEN g.skill_id IS NOT NULL THEN g.scope_kind ELSE 'global' END AS scope_kind,
            CASE WHEN pr.skill_id IS NOT NULL THEN pr.scope_key ELSE NULL END AS project_id
            FROM skill_packages AS p
            LEFT JOIN skill_enablements AS g ON g.skill_id=p.skill_id
              AND g.scope_kind='global' AND g.scope_key='__global__'
            LEFT JOIN skill_enablements AS pr ON pr.skill_id=p.skill_id
              AND pr.scope_kind='project' AND pr.scope_key=?
            WHERE p.retired_at IS NULL
            ORDER BY p.display_name COLLATE NOCASE, p.skill_id""",
            (project_id,),
        ).fetchall()
        return [
            {
                "skill_id": row["skill_id"], "content_sha256": row["content_sha256"],
                "display_name": row["display_name"], "version": row["version"],
                "description": row["description"], "scope_kind": row["scope_kind"],
                "project_id": row["project_id"], "selected_by_user": 0,
                "catalog_position": 0,
            }
            for row in rows if bool(row["effective_enabled"])
        ]

    async def finish_run(self, record: RunRecord) -> bool:
        return await self._write(self._finish_run_sync, record)

    async def cancel_run_with_interaction_cleanup(
        self,
        session_id: str,
        run_id: str,
        actor_id: str,
        reason: str = "user_requested",
    ) -> bool:
        return await self._write(
            self._cancel_run_with_interaction_cleanup_sync,
            session_id, run_id, actor_id, reason,
        )

    def _cancel_run_with_interaction_cleanup_sync(
        self, session_id: str, run_id: str, actor_id: str, reason: str
    ) -> bool:
        safe_reason = str(reason).strip()[:120] or "user_requested"
        now = datetime.now(timezone.utc)
        with self._transaction() as connection:
            session = connection.execute(
                "SELECT actor_id, status, revision FROM sessions WHERE session_id=?",
                (session_id,),
            ).fetchone()
            run = connection.execute(
                "SELECT status FROM runs WHERE run_id=? AND session_id=?",
                (run_id, session_id),
            ).fetchone()
            if session is None or run is None or session["actor_id"] != actor_id:
                return False
            if run["status"] not in {RunStatus.PENDING.value, RunStatus.RUNNING.value}:
                return False
            updated = connection.execute(
                """UPDATE runs SET status='cancelled', completed_at=?, cancel_reason=?
                WHERE run_id=? AND session_id=? AND status IN ('pending','running')""",
                (_dump_datetime(now), safe_reason, run_id, session_id),
            )
            if updated.rowcount != 1:
                return False
            interactions = connection.execute(
                """SELECT interaction_id, interaction_json FROM interactions
                WHERE session_id=? AND status='pending'""",
                (session_id,),
            ).fetchall()
            interactions = tuple(
                item for item in interactions
                if _interaction_source_run_id(item["interaction_json"]) == run_id
            )
            for item in interactions:
                try:
                    current = InteractionRequest.model_validate_json(item["interaction_json"])
                    replacement = current.model_copy(update={
                        "status": InteractionStatus.CANCELLED,
                        "decided_at": now,
                        "decided_by": actor_id,
                        "response": None,
                        "record_revision": current.record_revision + 1,
                    })
                    connection.execute(
                        """UPDATE interactions SET status='cancelled', interaction_json=?, expires_at=?, record_revision=?
                        WHERE interaction_id=? AND status='pending'""",
                        (replacement.model_dump_json(), _dump_datetime(now), replacement.record_revision, item["interaction_id"]),
                    )
                except Exception:
                    # Keep the transaction fail-closed if a legacy payload is malformed.
                    connection.execute(
                        """UPDATE interactions SET status='cancelled', expires_at=?
                        WHERE interaction_id=? AND status='pending'""",
                        (_dump_datetime(now), item["interaction_id"]),
                    )
            error = _dump_json({
                "code": "run_cancelled", "category": "cancelled",
                "safe_message": "Run cancelled by the user",
                "reason": safe_reason,
            })
            connection.execute(
                """UPDATE tool_calls SET status='interrupted', dispatch_phase='not_claimed',
                error_json=?, completed_at=?, record_revision=record_revision+1
                WHERE session_id=? AND source_run_id=? AND status='awaiting_interaction'""",
                (error, _dump_datetime(now), session_id, run_id),
            )
            connection.execute(
                """UPDATE sessions SET status='open', phase='discussion', revision=revision+1,
                updated_at=? WHERE session_id=? AND revision=?""",
                (_dump_datetime(now), session_id, session["revision"]),
            )
            return True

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
                output_tokens=?, cached_tokens=?, usage_reported=?, llm_latency_ms=?, tool_latency_ms=?,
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
                    int(record.usage_reported),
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
                usage_complete=usage.usage_complete and record.usage_reported,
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
                    """INSERT INTO tool_calls(
                    part_id, session_id, source_run_id, source_message_id,
                    root_user_message_id, source_call_id, tool_name, arguments_json,
                    arguments_digest, status, effect_kind, dispatch_phase, dispatch_token,
                    operation_run_id, operation_call_id, prepared_action_id,
                    prepared_action_hash, interaction_id, approval_id, authorization_id,
                    grant_id, receipt_id, verification_fact_ids_json, result_json, error_json,
                    artifact_ids_json, created_at, started_at, completed_at, record_revision
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    _tool_call_values(call),
                )

    async def list_messages(self, session_id: str) -> tuple[MessageRecord, ...]:
        return await self._read(self._list_messages_sync, session_id)

    async def list_message_attachments(self, session_id: str) -> dict[str, tuple[dict[str, object], ...]]:
        return await self._read(self._list_message_attachments_sync, session_id)

    def _list_message_attachments_sync(self, session_id: str) -> dict[str, tuple[dict[str, object], ...]]:
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT ma.message_id, ma.ordinal, a.attachment_id, a.display_name,
                a.sniffed_media_type, a.byte_count, a.state
                FROM message_attachments ma JOIN attachments a ON a.attachment_id=ma.attachment_id
                WHERE ma.session_id=? ORDER BY ma.message_id, ma.ordinal""",
                (session_id,),
            ).fetchall()
        grouped: dict[str, list[dict[str, object]]] = {}
        for row in rows:
            grouped.setdefault(str(row["message_id"]), []).append({
                "attachment_id": str(row["attachment_id"]),
                "name": str(row["display_name"]),
                "media_type": str(row["sniffed_media_type"]),
                "byte_count": int(row["byte_count"]),
                "state": str(row["state"]),
                "kind": "image" if str(row["sniffed_media_type"]).startswith("image/") else "document",
                "preview_available": str(row["sniffed_media_type"]).startswith("image/"),
                "preview_url": (
                    f"/api/attachments/{row['attachment_id']}/preview"
                    if str(row["sniffed_media_type"]).startswith("image/") else None
                ),
            })
        return {key: tuple(value) for key, value in grouped.items()}

    def _list_messages_sync(self, session_id: str) -> tuple[MessageRecord, ...]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM messages WHERE session_id=? ORDER BY sequence", (session_id,)
            ).fetchall()
        return tuple(_message_from_row(row) for row in rows)

    async def get_working_summary(
        self, session_id: str
    ) -> SessionWorkingSummary | None:
        return await self._read(self._get_working_summary_sync, session_id)

    def _get_working_summary_sync(
        self, session_id: str
    ) -> SessionWorkingSummary | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM session_working_summaries WHERE session_id=?", (session_id,)
            ).fetchone()
        return _working_summary_from_row(row) if row is not None else None

    async def save_working_summary(
        self, summary: SessionWorkingSummary, *, expected_revision: int
    ) -> bool:
        return await self._write(
            self._save_working_summary_sync, summary, expected_revision
        )

    def _save_working_summary_sync(
        self, summary: SessionWorkingSummary, expected_revision: int
    ) -> bool:
        if expected_revision < 0:
            raise ValueError("expected working summary revision must not be negative")
        with self._transaction() as connection:
            existing = connection.execute(
                "SELECT revision FROM session_working_summaries WHERE session_id=?",
                (summary.session_id,),
            ).fetchone()
            if existing is None:
                if expected_revision != 0:
                    return False
                connection.execute(
                    """INSERT INTO session_working_summaries(
                    session_id,content,last_summarized_message_id,tokens_at_last_success,
                    tool_call_cursor,revision,lease_owner,lease_expires_at
                    ) VALUES (?,?,?,?,?,?,NULL,NULL)""",
                    (
                        summary.session_id, summary.content,
                        summary.last_summarized_message_id,
                        summary.tokens_at_last_success, summary.tool_call_cursor,
                        summary.revision,
                    ),
                )
                return True
            if int(existing["revision"]) != expected_revision:
                return False
            cursor = connection.execute(
                """UPDATE session_working_summaries SET
                content=?,last_summarized_message_id=?,tokens_at_last_success=?,
                tool_call_cursor=?,revision=?,lease_owner=NULL,lease_expires_at=NULL
                WHERE session_id=? AND revision=?""",
                (
                    summary.content, summary.last_summarized_message_id,
                    summary.tokens_at_last_success, summary.tool_call_cursor,
                    summary.revision, summary.session_id, expected_revision,
                ),
            )
            return cursor.rowcount == 1

    async def acquire_working_summary_lease(
        self, session_id: str, *, owner: str, now: datetime, lease_seconds: float
    ) -> bool:
        return await self._write(
            self._acquire_working_summary_lease_sync,
            session_id, owner, now, lease_seconds,
        )

    def _acquire_working_summary_lease_sync(
        self, session_id: str, owner: str, now: datetime, lease_seconds: float
    ) -> bool:
        if not owner.strip() or lease_seconds <= 0:
            raise ValueError("working summary lease is invalid")
        expiry = now + timedelta(seconds=lease_seconds)
        with self._transaction() as connection:
            cursor = connection.execute(
                """UPDATE session_working_summaries
                SET lease_owner=?, lease_expires_at=?
                WHERE session_id=?
                  AND (lease_expires_at IS NULL OR lease_expires_at < ? OR lease_owner=?)""",
                (owner, _dump_datetime(expiry), session_id, _dump_datetime(now), owner),
            )
            return cursor.rowcount == 1

    async def release_working_summary_lease(self, session_id: str, *, owner: str) -> None:
        await self._write(self._release_working_summary_lease_sync, session_id, owner)

    def _release_working_summary_lease_sync(self, session_id: str, owner: str) -> None:
        with self._transaction() as connection:
            connection.execute(
                """UPDATE session_working_summaries
                SET lease_owner=NULL, lease_expires_at=NULL
                WHERE session_id=? AND lease_owner=?""",
                (session_id, owner),
            )

    async def append_context_compaction(self, record: ContextCompactionRecord) -> None:
        await self._write(self._append_context_compaction_sync, record)

    def _append_context_compaction_sync(
        self, record: ContextCompactionRecord
    ) -> None:
        with self._transaction() as connection:
            connection.execute(
                """INSERT INTO context_compactions(
                compaction_id,session_id,run_id,message_id,strategy,trigger,
                coverage_start_message_id,coverage_end_message_id,tail_start_message_id,
                before_tokens,after_tokens,recovery_material_json,failure_reason,created_at,
                prompt_id,prompt_runtime_version,prompt_runtime_sha256
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    record.compaction_id, record.session_id, record.run_id,
                    record.message_id, record.strategy, record.trigger,
                    record.coverage_start_message_id,
                    record.coverage_end_message_id, record.tail_start_message_id,
                    record.before_tokens, record.after_tokens,
                    _dump_json(record.recovery_material), record.failure_reason,
                    _dump_datetime(record.created_at),
                    record.prompt_id, record.prompt_runtime_version,
                    record.prompt_runtime_sha256,
                ),
            )

    async def list_context_compactions(
        self, session_id: str
    ) -> tuple[ContextCompactionRecord, ...]:
        return await self._read(self._list_context_compactions_sync, session_id)

    def _list_context_compactions_sync(
        self, session_id: str
    ) -> tuple[ContextCompactionRecord, ...]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM context_compactions WHERE session_id=? ORDER BY created_at,compaction_id",
                (session_id,),
            ).fetchall()
        return tuple(_context_compaction_from_row(row) for row in rows)

    async def append_runtime_event(
        self, event: RuntimeEvent, *, subscription_ids: tuple[str, ...]
    ) -> None:
        await self._write(self._append_runtime_event_sync, event, subscription_ids)

    def _append_runtime_event_sync(
        self, event: RuntimeEvent, subscription_ids: tuple[str, ...]
    ) -> None:
        identifiers = tuple(sorted(set(subscription_ids)))
        if any(not value.strip() for value in identifiers):
            raise ValueError("runtime event subscription id is blank")
        with self._transaction() as connection:
            connection.execute(
                """INSERT OR IGNORE INTO runtime_events(
                run_id,sequence,event_type,payload_json,occurred_at
                ) VALUES (?,?,?,?,?)""",
                (
                    event.run_id, event.sequence, event.type.value,
                    _dump_json(event.payload), _dump_datetime(event.occurred_at),
                ),
            )
            for subscription_id in identifiers:
                connection.execute(
                    """INSERT OR IGNORE INTO runtime_event_delivery_outbox(
                    run_id,sequence,subscription_id,status,attempts,next_attempt_at,
                    lease_owner,lease_expires_at,delivered_at,last_error_code
                    ) VALUES (?,?,?,'pending',0,?,NULL,NULL,NULL,NULL)""",
                    (event.run_id, event.sequence, subscription_id, _dump_datetime(event.occurred_at)),
                )

    async def claim_runtime_event_deliveries(
        self, *, owner: str, now: datetime, lease_seconds: float, limit: int
    ) -> tuple[RuntimeEventDelivery, ...]:
        return await self._write(
            self._claim_runtime_event_deliveries_sync,
            owner, now, lease_seconds, limit,
        )

    def _claim_runtime_event_deliveries_sync(
        self, owner: str, now: datetime, lease_seconds: float, limit: int
    ) -> tuple[RuntimeEventDelivery, ...]:
        if not owner.strip() or lease_seconds <= 0 or not 1 <= limit <= 256:
            raise ValueError("runtime event delivery claim is invalid")
        now_text = _dump_datetime(now)
        expiry_text = _dump_datetime(now + timedelta(seconds=lease_seconds))
        with self._transaction() as connection:
            rows = connection.execute(
                """SELECT o.run_id,o.sequence,o.subscription_id,o.attempts,
                       e.event_type,e.payload_json,e.occurred_at
                FROM runtime_event_delivery_outbox o
                JOIN runtime_events e ON e.run_id=o.run_id AND e.sequence=o.sequence
                WHERE (o.status IN ('pending','retry') AND o.next_attempt_at<=?)
                   OR (o.status='leased' AND o.lease_expires_at<?)
                ORDER BY e.occurred_at,o.run_id,o.sequence,o.subscription_id
                LIMIT ?""",
                (now_text, now_text, limit),
            ).fetchall()
            claimed: list[RuntimeEventDelivery] = []
            for row in rows:
                cursor = connection.execute(
                    """UPDATE runtime_event_delivery_outbox
                    SET status='leased',lease_owner=?,lease_expires_at=?
                    WHERE run_id=? AND sequence=? AND subscription_id=?
                      AND ((status IN ('pending','retry') AND next_attempt_at<=?)
                        OR (status='leased' AND lease_expires_at<?))""",
                    (
                        owner, expiry_text, row["run_id"], row["sequence"],
                        row["subscription_id"], now_text, now_text,
                    ),
                )
                if cursor.rowcount != 1:
                    continue
                claimed.append(RuntimeEventDelivery(
                    event=RuntimeEvent(
                        type=RuntimeEventType(str(row["event_type"])),
                        run_id=str(row["run_id"]), sequence=int(row["sequence"]),
                        occurred_at=_load_datetime(str(row["occurred_at"])),
                        payload=json.loads(str(row["payload_json"])),
                    ),
                    subscription_id=str(row["subscription_id"]),
                    attempts=int(row["attempts"]),
                ))
        return tuple(claimed)

    async def acknowledge_runtime_event_delivery(
        self, delivery: RuntimeEventDelivery, *, owner: str, now: datetime
    ) -> bool:
        return await self._write(
            self._acknowledge_runtime_event_delivery_sync, delivery, owner, now
        )

    def _acknowledge_runtime_event_delivery_sync(
        self, delivery: RuntimeEventDelivery, owner: str, now: datetime
    ) -> bool:
        with self._transaction() as connection:
            cursor = connection.execute(
                """UPDATE runtime_event_delivery_outbox
                SET status='delivered',delivered_at=?,lease_owner=NULL,lease_expires_at=NULL,
                    last_error_code=NULL
                WHERE run_id=? AND sequence=? AND subscription_id=?
                  AND status='leased' AND lease_owner=?""",
                (
                    _dump_datetime(now), delivery.event.run_id, delivery.event.sequence,
                    delivery.subscription_id, owner,
                ),
            )
            return cursor.rowcount == 1

    async def retry_runtime_event_delivery(
        self, delivery: RuntimeEventDelivery, *, owner: str, now: datetime,
        retry_after_seconds: float, max_attempts: int,
    ) -> bool:
        return await self._write(
            self._retry_runtime_event_delivery_sync,
            delivery, owner, now, retry_after_seconds, max_attempts,
        )

    def _retry_runtime_event_delivery_sync(
        self, delivery: RuntimeEventDelivery, owner: str, now: datetime,
        retry_after_seconds: float, max_attempts: int,
    ) -> bool:
        if retry_after_seconds < 0 or max_attempts < 1:
            raise ValueError("runtime event retry is invalid")
        next_attempt = delivery.attempts + 1
        status = "dead_letter" if next_attempt >= max_attempts else "retry"
        with self._transaction() as connection:
            cursor = connection.execute(
                """UPDATE runtime_event_delivery_outbox
                SET status=?,attempts=?,next_attempt_at=?,lease_owner=NULL,
                    lease_expires_at=NULL,last_error_code='subscriber_failed'
                WHERE run_id=? AND sequence=? AND subscription_id=?
                  AND status='leased' AND lease_owner=?""",
                (
                    status, next_attempt,
                    _dump_datetime(now + timedelta(seconds=retry_after_seconds)),
                    delivery.event.run_id, delivery.event.sequence,
                    delivery.subscription_id, owner,
                ),
            )
            return cursor.rowcount == 1

    async def list_tool_calls(self, session_id: str) -> tuple[ToolCallRecord, ...]:
        return await self._read(self._list_tool_calls_sync, session_id)

    def _list_tool_calls_sync(self, session_id: str) -> tuple[ToolCallRecord, ...]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM tool_calls WHERE session_id=? ORDER BY created_at, part_id",
                (session_id,),
            ).fetchall()
        return tuple(_tool_call_from_row(row) for row in rows)

    async def update_task_record(
        self,
        session_id: str,
        root_user_message_id: str,
        content: UpdateTaskRecordInput,
    ) -> PersistedTaskRecord:
        return await self._write(
            self._update_task_record_sync,
            session_id,
            root_user_message_id,
            content,
        )

    def _update_task_record_sync(
        self,
        session_id: str,
        root_user_message_id: str,
        content: UpdateTaskRecordInput,
    ) -> PersistedTaskRecord:
        now = datetime.now(timezone.utc)
        with self._transaction() as connection:
            root = connection.execute(
                """SELECT 1 FROM messages
                WHERE message_id=? AND session_id=? AND role='user'""",
                (root_user_message_id, session_id),
            ).fetchone()
            if root is None:
                raise ValueError("TaskRecord root user message is not authoritative")
            latest = connection.execute(
                """SELECT record_json FROM task_records
                WHERE session_id=? AND root_user_message_id=?
                ORDER BY revision DESC LIMIT 1""",
                (session_id, root_user_message_id),
            ).fetchone()
            previous = (
                PersistedTaskRecord.model_validate_json(latest["record_json"])
                if latest is not None
                else None
            )
            record = PersistedTaskRecord(
                task_record_id=f"task-record-{uuid4().hex}",
                session_id=session_id,
                root_user_message_id=root_user_message_id,
                revision=(previous.revision + 1 if previous is not None else 1),
                created_at=(previous.created_at if previous is not None else now),
                updated_at=now,
                content=content,
            )
            connection.execute(
                """INSERT INTO task_records
                (task_record_id,session_id,root_user_message_id,revision,
                 record_json,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?)""",
                (
                    record.task_record_id,
                    record.session_id,
                    record.root_user_message_id,
                    record.revision,
                    record.model_dump_json(),
                    _dump_datetime(record.created_at),
                    _dump_datetime(record.updated_at),
                ),
            )
        return record

    async def get_latest_task_record(
        self, session_id: str, root_user_message_id: str
    ) -> PersistedTaskRecord | None:
        return await self._read(
            self._get_latest_task_record_sync, session_id, root_user_message_id
        )

    def _get_latest_task_record_sync(
        self, session_id: str, root_user_message_id: str
    ) -> PersistedTaskRecord | None:
        with self._connection() as connection:
            row = connection.execute(
                """SELECT record_json FROM task_records
                WHERE session_id=? AND root_user_message_id=?
                ORDER BY revision DESC LIMIT 1""",
                (session_id, root_user_message_id),
            ).fetchone()
        return (
            PersistedTaskRecord.model_validate_json(row["record_json"])
            if row is not None
            else None
        )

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
                """UPDATE tool_calls SET status=?, dispatch_phase=?, dispatch_token=?,
                operation_run_id=?, operation_call_id=?, prepared_action_id=?,
                prepared_action_hash=?, interaction_id=?, approval_id=?, authorization_id=?,
                grant_id=?, receipt_id=?, verification_fact_ids_json=?, result_json=?,
                error_json=?, artifact_ids_json=?, started_at=?, completed_at=?, record_revision=?
                WHERE part_id=? AND status=? AND record_revision=?""",
                (
                    replacement.status.value,
                    replacement.dispatch_phase.value,
                    replacement.dispatch_token,
                    replacement.operation_run_id,
                    replacement.operation_call_id,
                    replacement.prepared_action_id,
                    replacement.prepared_action_hash,
                    replacement.interaction_id,
                    replacement.approval_id,
                    replacement.authorization_id,
                    replacement.grant_id,
                    replacement.receipt_id,
                    _dump_json(replacement.verification_fact_ids),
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

    async def save_prepared_action(self, action: PreparedAction) -> None:
        await self._write(self._save_prepared_action_sync, action)

    async def prepare_effect_tool_call(
        self,
        session_id: str,
        source_call_id: str,
        *,
        action: PreparedAction,
        decision: GovernanceDecision,
    ) -> bool:
        return await self._write(
            self._prepare_effect_tool_call_sync,
            session_id,
            source_call_id,
            action,
            decision,
        )

    def _prepare_effect_tool_call_sync(
        self,
        session_id: str,
        source_call_id: str,
        action: PreparedAction,
        decision: GovernanceDecision,
    ) -> bool:
        if (
            action.session_id != session_id
            or action.source_call_id != source_call_id
            or decision.prepared_action_id != action.action_id
            or decision.prepared_action_hash != action.action_hash
        ):
            raise ValueError("prepared action transaction identities do not match")
        with self._transaction() as connection:
            row = connection.execute(
                """SELECT part_id,status,record_revision FROM tool_calls
                WHERE session_id=? AND source_call_id=? AND status='proposed'
                ORDER BY created_at DESC LIMIT 1""",
                (session_id, source_call_id),
            ).fetchone()
            if row is None:
                return False
            connection.execute(
                """INSERT INTO prepared_actions
                (action_id,session_id,source_call_id,action_hash,status,action_json,created_at)
                VALUES (?,?,?,?,?,?,?)""",
                (
                    action.action_id,
                    action.session_id,
                    action.source_call_id,
                    action.action_hash,
                    "prepared",
                    action.model_dump_json(),
                    _dump_datetime(action.created_at),
                ),
            )
            connection.execute(
                """INSERT INTO governance_decisions
                (decision_id,session_id,prepared_action_id,prepared_action_hash,
                 disposition,decision_json,evaluated_at) VALUES (?,?,?,?,?,?,?)""",
                (
                    decision.decision_id,
                    session_id,
                    decision.prepared_action_id,
                    decision.prepared_action_hash,
                    decision.disposition,
                    decision.model_dump_json(),
                    _dump_datetime(decision.evaluated_at),
                ),
            )
            result = connection.execute(
                """UPDATE tool_calls SET prepared_action_id=?, prepared_action_hash=?,
                effect_kind=?, status='preparing', record_revision=record_revision+1
                WHERE part_id=? AND status='proposed' AND record_revision=?""",
                (
                    action.action_id,
                    action.action_hash,
                    action.effect.effect_class,
                    row["part_id"],
                    row["record_revision"],
                ),
            )
            if result.rowcount != 1:
                raise RuntimeError("prepared action ToolCall CAS failed")
            return True

    def _save_prepared_action_sync(self, action: PreparedAction) -> None:
        with self._transaction() as connection:
            connection.execute(
                """INSERT INTO prepared_actions
                (action_id,session_id,source_call_id,action_hash,status,action_json,created_at)
                VALUES (?,?,?,?,?,?,?)""",
                (action.action_id, action.session_id, action.source_call_id,
                 action.action_hash, "prepared", action.model_dump_json(),
                 _dump_datetime(action.created_at)),
            )

    async def get_prepared_action(self, action_id: str) -> PreparedAction | None:
        return await self._read(self._get_prepared_action_sync, action_id)

    def _get_prepared_action_sync(self, action_id: str) -> PreparedAction | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT action_json FROM prepared_actions WHERE action_id=?", (action_id,)
            ).fetchone()
        return PreparedAction.model_validate_json(row["action_json"]) if row else None

    async def save_governance_decision(
        self, session_id: str, decision: GovernanceDecision
    ) -> None:
        await self._write(self._save_governance_decision_sync, session_id, decision)

    def _save_governance_decision_sync(
        self, session_id: str, decision: GovernanceDecision
    ) -> None:
        with self._transaction() as connection:
            connection.execute(
                """INSERT INTO governance_decisions
                (decision_id,session_id,prepared_action_id,prepared_action_hash,
                 disposition,decision_json,evaluated_at) VALUES (?,?,?,?,?,?,?)""",
                (decision.decision_id, session_id, decision.prepared_action_id,
                 decision.prepared_action_hash, decision.disposition,
                 decision.model_dump_json(), _dump_datetime(decision.evaluated_at)),
            )

    async def save_authorization(
        self, authorization: SingleUseAuthorization
    ) -> None:
        await self._write(self._save_authorization_sync, authorization)

    def _save_authorization_sync(
        self, authorization: SingleUseAuthorization
    ) -> None:
        with self._transaction() as connection:
            existing = connection.execute(
                "SELECT authorization_json FROM authorizations WHERE authorization_id=?",
                (authorization.authorization_id,),
            ).fetchone()
            if existing is not None:
                persisted = SingleUseAuthorization.model_validate_json(
                    existing["authorization_json"]
                )
                if persisted.model_copy(update={"consumed_at": None}) != authorization:
                    raise ValueError("authorization identity already binds different facts")
                return
            connection.execute(
                """INSERT INTO authorizations
                (authorization_id,session_id,approval_id,action_plan_id,subject_digest,
                 max_uses,used_count,expires_at,status,created_at,authorization_json)
                VALUES (?,?,?,?,?,1,0,?,'active',?,?)""",
                (
                    authorization.authorization_id,
                    authorization.session_id,
                    authorization.interaction_id,
                    authorization.prepared_action_id,
                    authorization.prepared_action_hash,
                    _dump_datetime(authorization.expires_at),
                    _dump_datetime(authorization.issued_at),
                    authorization.model_dump_json(),
                ),
            )

    async def save_reusable_grant(self, grant: ReusableGrant) -> None:
        await self._write(self._save_reusable_grant_sync, grant)

    def _save_reusable_grant_sync(self, grant: ReusableGrant) -> None:
        with self._transaction() as connection:
            existing = connection.execute(
                "SELECT rule_json FROM reusable_grants WHERE grant_id=?",
                (grant.grant_id,),
            ).fetchone()
            if existing is not None:
                if ReusableGrant.model_validate_json(existing["rule_json"]) != grant:
                    raise ValueError("reusable grant identity already binds different facts")
                return
            connection.execute(
                """INSERT INTO reusable_grants
                (grant_id,session_id,rule_json,scope_revision,config_revision,
                 status,created_at,revoked_at) VALUES (?,?,?,?,?,'active',?,NULL)""",
                (
                    grant.grant_id,
                    grant.session_id,
                    grant.model_dump_json(),
                    grant.session_scope_revision,
                    grant.config_revision,
                    _dump_datetime(grant.created_at),
                ),
            )

    async def list_reusable_grants(
        self, session_id: str
    ) -> tuple[ReusableGrant, ...]:
        return await self._read(self._list_reusable_grants_sync, session_id)

    def _list_reusable_grants_sync(
        self, session_id: str
    ) -> tuple[ReusableGrant, ...]:
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT rule_json FROM reusable_grants
                WHERE session_id=? AND status='active' ORDER BY created_at,grant_id""",
                (session_id,),
            ).fetchall()
        return tuple(ReusableGrant.model_validate_json(row["rule_json"]) for row in rows)

    async def revoke_reusable_grants(
        self, session_id: str, *, revoked_at: datetime
    ) -> int:
        return await self._write(
            self._revoke_reusable_grants_sync, session_id, revoked_at
        )

    def _revoke_reusable_grants_sync(
        self, session_id: str, revoked_at: datetime
    ) -> int:
        with self._transaction() as connection:
            rows = connection.execute(
                """SELECT grant_id,rule_json FROM reusable_grants
                WHERE session_id=? AND status='active'""",
                (session_id,),
            ).fetchall()
            for row in rows:
                grant = ReusableGrant.model_validate_json(row["rule_json"]).model_copy(
                    update={"revoked_at": revoked_at}
                )
                connection.execute(
                    """UPDATE reusable_grants
                    SET status='revoked',revoked_at=?,rule_json=? WHERE grant_id=?""",
                    (
                        _dump_datetime(revoked_at),
                        grant.model_dump_json(),
                        row["grant_id"],
                    ),
                )
            return len(rows)

    async def save_interaction(self, request: InteractionRequest) -> None:
        await self._write(self._save_interaction_sync, request)

    def _save_interaction_sync(self, request: InteractionRequest) -> None:
        with self._transaction() as connection:
            connection.execute(
                """INSERT INTO interactions
                (interaction_id,session_id,source_call_id,prepared_action_id,
                 prepared_action_hash,kind,status,interaction_json,expires_at,record_revision)
                VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (request.interaction_id, request.session_id, request.source_call_id,
                 request.prepared_action_id, request.prepared_action_hash,
                 request.kind.value, request.status.value, request.model_dump_json(),
                 _dump_optional_datetime(request.expires_at), request.record_revision),
            )

    async def get_interaction(self, interaction_id: str) -> InteractionRequest | None:
        return await self._read(self._get_interaction_sync, interaction_id)

    def _get_interaction_sync(self, interaction_id: str) -> InteractionRequest | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT interaction_json FROM interactions WHERE interaction_id=?",
                (interaction_id,),
            ).fetchone()
        return InteractionRequest.model_validate_json(row["interaction_json"]) if row else None

    async def list_interactions(self, session_id: str) -> tuple[InteractionRequest, ...]:
        return await self._read(self._list_interactions_sync, session_id)

    def _list_interactions_sync(self, session_id: str) -> tuple[InteractionRequest, ...]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT interaction_json FROM interactions WHERE session_id=? ORDER BY rowid",
                (session_id,),
            ).fetchall()
        return tuple(InteractionRequest.model_validate_json(row["interaction_json"]) for row in rows)

    async def get_pending_interaction(self, session_id: str) -> InteractionRequest | None:
        return await self._read(self._get_pending_interaction_sync, session_id)

    def _get_pending_interaction_sync(self, session_id: str) -> InteractionRequest | None:
        with self._connection() as connection:
            row = connection.execute(
                """SELECT interaction_json FROM interactions
                WHERE session_id=? AND (
                    status='pending'
                    OR (status='approved' AND EXISTS (
                        SELECT 1 FROM tool_calls tc
                        WHERE tc.interaction_id=interactions.interaction_id
                        AND (
                            tc.status='awaiting_interaction'
                            OR (tc.status='running' AND tc.dispatch_phase='claimed')
                        )
                    ))
                ) ORDER BY rowid DESC LIMIT 1""",
                (session_id,),
            ).fetchone()
        return InteractionRequest.model_validate_json(row["interaction_json"]) if row else None

    async def compare_and_set_interaction(
        self, replacement: InteractionRequest, *, expected_record_revision: int
    ) -> bool:
        return await self._write(
            self._compare_and_set_interaction_sync, replacement, expected_record_revision
        )

    def _compare_and_set_interaction_sync(
        self, replacement: InteractionRequest, expected_record_revision: int
    ) -> bool:
        with self._transaction() as connection:
            result = connection.execute(
                """UPDATE interactions SET status=?,interaction_json=?,expires_at=?,
                record_revision=? WHERE interaction_id=? AND status='pending'
                AND record_revision=?""",
                (replacement.status.value, replacement.model_dump_json(),
                 _dump_optional_datetime(replacement.expires_at), replacement.record_revision,
                 replacement.interaction_id, expected_record_revision),
            )
            return result.rowcount == 1

    async def save_verification_fact(
        self, session_id: str, fact: VerificationFact
    ) -> None:
        await self._write(self._save_verification_fact_sync, session_id, fact)

    def _save_verification_fact_sync(
        self, session_id: str, fact: VerificationFact
    ) -> None:
        with self._transaction() as connection:
            connection.execute(
                """INSERT INTO verification_facts
                (fact_id,session_id,prepared_action_id,prepared_action_hash,source_call_id,
                 disposition,fact_json,observed_at) VALUES (?,?,?,?,?,?,?,?)""",
                (fact.fact_id, session_id, fact.prepared_action_id,
                 fact.prepared_action_hash, fact.source_call_id, fact.disposition.value,
                 fact.model_dump_json(), _dump_datetime(fact.observed_at)),
            )

    async def list_verification_facts(
        self, session_id: str
    ) -> tuple[VerificationFact, ...]:
        return await self._read(self._list_verification_facts_sync, session_id)

    def _list_verification_facts_sync(
        self, session_id: str
    ) -> tuple[VerificationFact, ...]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT fact_json FROM verification_facts WHERE session_id=? ORDER BY rowid",
                (session_id,),
            ).fetchall()
        return tuple(VerificationFact.model_validate_json(row["fact_json"]) for row in rows)

    async def bind_prepared_action(
        self, session_id: str, source_call_id: str, *,
        prepared_action_id: str, prepared_action_hash: str,
    ) -> bool:
        return await self._write(
            self._bind_tool_call_sync, session_id, source_call_id,
            "prepared_action_id=?, prepared_action_hash=?, status='preparing'",
            (prepared_action_id, prepared_action_hash),
        )

    async def bind_interaction(
        self, session_id: str, source_call_id: str, *, interaction_id: str,
    ) -> bool:
        return await self._write(
            self._bind_tool_call_sync, session_id, source_call_id,
            "interaction_id=?, status='awaiting_interaction'", (interaction_id,),
        )

    def _bind_tool_call_sync(
        self, session_id: str, source_call_id: str, assignments: str,
        values: tuple[object, ...],
    ) -> bool:
        with self._transaction() as connection:
            row = connection.execute(
                """SELECT part_id,status,record_revision FROM tool_calls
                WHERE session_id=? AND source_call_id=? AND status IN ('proposed','preparing')
                ORDER BY created_at DESC LIMIT 1""", (session_id, source_call_id)
            ).fetchone()
            if row is None:
                return False
            result = connection.execute(
                f"UPDATE tool_calls SET {assignments}, record_revision=record_revision+1 "
                "WHERE part_id=? AND status=? AND record_revision=?",
                (*values, row["part_id"], row["status"], row["record_revision"]),
            )
            return result.rowcount == 1

    async def mark_tool_call_running(
        self,
        session_id: str,
        source_call_id: str,
        *,
        operation_run_id: str,
        operation_call_id: str,
        dispatch_token: str,
        grant_id: str | None = None,
        effect_kind: str | None = None,
    ) -> bool:
        return await self._write(
            self._mark_tool_call_running_sync,
            session_id,
            source_call_id,
            operation_run_id,
            operation_call_id,
            dispatch_token,
            grant_id,
            effect_kind,
        )

    def _mark_tool_call_running_sync(
        self,
        session_id: str,
        source_call_id: str,
        operation_run_id: str,
        operation_call_id: str,
        dispatch_token: str,
        grant_id: str | None,
        effect_kind: str | None,
    ) -> bool:
        now = datetime.now(timezone.utc)
        with self._transaction() as connection:
            row = connection.execute(
                """SELECT * FROM tool_calls
                WHERE session_id=? AND source_call_id=? AND status IN ('proposed','preparing','awaiting_interaction')
                ORDER BY created_at DESC LIMIT 1""",
                (session_id, source_call_id),
            ).fetchone()
            if row is None:
                return False
            current = _tool_call_from_row(row)
            preparing = (
                current.transition(ToolCallStatus.PREPARING, now=now)
                if current.status is ToolCallStatus.PROPOSED else current
            )
            replacement = preparing.transition(
                ToolCallStatus.RUNNING,
                now=now,
                operation_run_id=operation_run_id,
                operation_call_id=operation_call_id,
                dispatch_phase=DispatchPhase.CLAIMED,
                dispatch_token=dispatch_token,
            )
            replacement = replace(
                replacement,
                effect_kind=effect_kind or replacement.effect_kind,
            )
            result = connection.execute(
                """UPDATE tool_calls SET status=?, effect_kind=?, dispatch_phase='claimed', dispatch_token=?,
                operation_run_id=?, operation_call_id=?, grant_id=?, started_at=?, record_revision=?
                WHERE part_id=? AND status=? AND record_revision=?""",
                (
                    replacement.status.value,
                    replacement.effect_kind,
                    dispatch_token,
                    replacement.operation_run_id,
                    replacement.operation_call_id,
                    grant_id,
                    _dump_datetime(now),
                    replacement.record_revision,
                    current.part_id,
                    current.status.value,
                    current.record_revision,
                ),
            )
            return result.rowcount == 1

    async def consume_authorization_and_mark_running(
        self,
        session_id: str,
        source_call_id: str,
        *,
        authorization_id: str,
        interaction_id: str,
        prepared_action_id: str,
        prepared_action_hash: str,
        actor_id: str,
        operation_run_id: str,
        operation_call_id: str,
        dispatch_token: str,
    ) -> bool:
        return await self._write(
            self._consume_authorization_and_mark_running_sync,
            session_id,
            source_call_id,
            authorization_id,
            interaction_id,
            prepared_action_id,
            prepared_action_hash,
            actor_id,
            operation_run_id,
            operation_call_id,
            dispatch_token,
        )

    def _consume_authorization_and_mark_running_sync(
        self,
        session_id: str,
        source_call_id: str,
        authorization_id: str,
        interaction_id: str,
        prepared_action_id: str,
        prepared_action_hash: str,
        actor_id: str,
        operation_run_id: str,
        operation_call_id: str,
        dispatch_token: str,
    ) -> bool:
        now = datetime.now(timezone.utc)
        with self._transaction() as connection:
            authorization_row = connection.execute(
                """SELECT * FROM authorizations
                WHERE authorization_id=? AND session_id=? AND approval_id=?
                AND action_plan_id=? AND subject_digest=? AND status='active'
                AND max_uses=1 AND used_count=0""",
                (
                    authorization_id,
                    session_id,
                    interaction_id,
                    prepared_action_id,
                    prepared_action_hash,
                ),
            ).fetchone()
            if authorization_row is None or not authorization_row["authorization_json"]:
                return False
            authorization = SingleUseAuthorization.model_validate_json(
                authorization_row["authorization_json"]
            )
            if (
                authorization.session_id != session_id
                or authorization.interaction_id != interaction_id
                or authorization.prepared_action_id != prepared_action_id
                or authorization.prepared_action_hash != prepared_action_hash
                or authorization.actor_id != actor_id
                or authorization.consumed_at is not None
                or authorization.expires_at <= now
            ):
                return False
            interaction_row = connection.execute(
                """SELECT interaction_json FROM interactions
                WHERE interaction_id=? AND session_id=? AND source_call_id=?
                AND prepared_action_id=? AND prepared_action_hash=? AND status='approved'""",
                (
                    interaction_id,
                    session_id,
                    source_call_id,
                    prepared_action_id,
                    prepared_action_hash,
                ),
            ).fetchone()
            if interaction_row is None:
                return False
            interaction = InteractionRequest.model_validate_json(
                interaction_row["interaction_json"]
            )
            if interaction.decided_by != actor_id:
                return False
            call_row = connection.execute(
                """SELECT * FROM tool_calls
                WHERE session_id=? AND source_call_id=? AND status='awaiting_interaction'
                AND interaction_id=? AND prepared_action_id=? AND prepared_action_hash=?
                ORDER BY created_at DESC LIMIT 1""",
                (
                    session_id,
                    source_call_id,
                    interaction_id,
                    prepared_action_id,
                    prepared_action_hash,
                ),
            ).fetchone()
            if call_row is None:
                return False
            current = _tool_call_from_row(call_row)
            replacement = current.transition(
                ToolCallStatus.RUNNING,
                now=now,
                operation_run_id=operation_run_id,
                operation_call_id=operation_call_id,
                dispatch_phase=DispatchPhase.CLAIMED,
                dispatch_token=dispatch_token,
            )
            consumed = authorization.model_copy(update={"consumed_at": now})
            authorization_update = connection.execute(
                """UPDATE authorizations SET used_count=1,status='consumed',
                authorization_json=? WHERE authorization_id=? AND status='active'
                AND max_uses=1 AND used_count=0""",
                (consumed.model_dump_json(), authorization_id),
            )
            if authorization_update.rowcount != 1:
                return False
            call_update = connection.execute(
                """UPDATE tool_calls SET status='running',dispatch_phase='claimed',
                dispatch_token=?,operation_run_id=?,operation_call_id=?,authorization_id=?,
                approval_id=?,started_at=?,record_revision=?
                WHERE part_id=? AND status='awaiting_interaction' AND record_revision=?""",
                (
                    dispatch_token,
                    operation_run_id,
                    operation_call_id,
                    authorization_id,
                    interaction_id,
                    _dump_datetime(now),
                    replacement.record_revision,
                    current.part_id,
                    current.record_revision,
                ),
            )
            if call_update.rowcount != 1:
                raise RuntimeError("authorization consumed without ToolCall claim")
            return True

    async def mark_adapter_started(
        self, session_id: str, source_call_id: str, *, dispatch_token: str
    ) -> bool:
        return await self._write(
            self._mark_adapter_started_sync, session_id, source_call_id, dispatch_token
        )

    def _mark_adapter_started_sync(
        self, session_id: str, source_call_id: str, dispatch_token: str
    ) -> bool:
        with self._transaction() as connection:
            result = connection.execute(
                """UPDATE tool_calls SET dispatch_phase='adapter_started',
                record_revision=record_revision+1
                WHERE session_id=? AND source_call_id=? AND status='running'
                AND dispatch_phase='claimed' AND dispatch_token=?""",
                (session_id, source_call_id, dispatch_token),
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

    async def finalize_effect_tool_call(
        self,
        session_id: str,
        source_call_id: str,
        *,
        status: ToolCallStatus,
        result: Mapping[str, Any] | None,
        error: Mapping[str, Any] | None,
        artifact_ids: tuple[str, ...],
        receipt: ToolReceipt,
        verification_fact: VerificationFact,
    ) -> bool:
        return await self._write(
            self._finalize_effect_tool_call_sync,
            session_id, source_call_id, status, result, error, artifact_ids,
            receipt, verification_fact,
        )

    def _finalize_effect_tool_call_sync(
        self,
        session_id: str,
        source_call_id: str,
        status: ToolCallStatus,
        result: Mapping[str, Any] | None,
        error: Mapping[str, Any] | None,
        artifact_ids: tuple[str, ...],
        receipt: ToolReceipt,
        verification_fact: VerificationFact,
    ) -> bool:
        if status not in TERMINAL_TOOL_CALL_STATUSES or status is ToolCallStatus.UNKNOWN:
            raise ValueError("effect finalization requires a known terminal status")
        if (
            receipt.source_call_id != source_call_id
            or verification_fact.source_call_id != source_call_id
            or receipt.prepared_action_id != verification_fact.prepared_action_id
            or receipt.prepared_action_hash != verification_fact.prepared_action_hash
        ):
            raise ValueError("receipt and verification identities must match")
        now = receipt.committed_at
        with self._transaction() as connection:
            row = connection.execute(
                """SELECT * FROM tool_calls WHERE session_id=? AND source_call_id=?
                AND status='running' AND dispatch_phase='adapter_started'
                AND dispatch_token=? ORDER BY created_at DESC LIMIT 1""",
                (session_id, source_call_id, receipt.dispatch_token),
            ).fetchone()
            if row is None:
                return False
            current = _tool_call_from_row(row)
            if (
                current.prepared_action_id != receipt.prepared_action_id
                or current.prepared_action_hash != receipt.prepared_action_hash
            ):
                raise ValueError("receipt does not bind the authoritative PreparedAction")
            connection.execute(
                """INSERT INTO receipts
                (receipt_id,session_id,prepared_action_id,prepared_action_hash,
                 source_call_id,dispatch_token,receipt_json,committed_at)
                VALUES (?,?,?,?,?,?,?,?)""",
                (receipt.receipt_id, session_id, receipt.prepared_action_id,
                 receipt.prepared_action_hash, source_call_id, receipt.dispatch_token,
                 receipt.model_dump_json(), _dump_datetime(now)),
            )
            connection.execute(
                """INSERT INTO verification_facts
                (fact_id,session_id,prepared_action_id,prepared_action_hash,
                 source_call_id,disposition,fact_json,observed_at)
                VALUES (?,?,?,?,?,?,?,?)""",
                (verification_fact.fact_id, session_id,
                 verification_fact.prepared_action_id,
                 verification_fact.prepared_action_hash, source_call_id,
                 verification_fact.disposition.value,
                 verification_fact.model_dump_json(),
                 _dump_datetime(verification_fact.observed_at)),
            )
            updated = connection.execute(
                """UPDATE tool_calls SET status=?, dispatch_phase='receipt_committed',
                receipt_id=?, verification_fact_ids_json=?, result_json=?, error_json=?,
                artifact_ids_json=?, completed_at=?, record_revision=record_revision+1
                WHERE part_id=? AND status='running' AND dispatch_phase='adapter_started'
                AND dispatch_token=? AND record_revision=?""",
                (status.value, receipt.receipt_id,
                 _dump_json((verification_fact.fact_id,)),
                 _dump_optional_json(result), _dump_optional_json(error),
                 _dump_json(artifact_ids), _dump_datetime(now), current.part_id,
                 receipt.dispatch_token, current.record_revision),
            )
            if updated.rowcount != 1:
                raise sqlite3.IntegrityError("effect finalization CAS failed")
            for reference in artifact_ids:
                artifact_id = reference.removeprefix("artifact://")
                connection.execute(
                    "UPDATE artifacts SET tool_call_part_id=? WHERE artifact_id=? AND session_id=?",
                    (current.part_id, artifact_id, session_id),
                )
            return True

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
                WHERE session_id=? AND source_call_id=? AND status IN
                ('proposed','preparing','awaiting_interaction','running')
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
                """UPDATE tool_calls SET status=?, dispatch_phase=?, result_json=?, error_json=?,
                artifact_ids_json=?, completed_at=?, record_revision=?
                WHERE part_id=? AND status=? AND record_revision=?""",
                (
                    replacement.status.value,
                    (
                        DispatchPhase.RECEIPT_COMMITTED.value
                        if current.status is ToolCallStatus.RUNNING
                        and current.dispatch_phase is DispatchPhase.ADAPTER_STARTED
                        and current.effect_kind in {"none", "read"}
                        and status is not ToolCallStatus.UNKNOWN
                        else current.dispatch_phase.value
                    ),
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

    async def recover_orphaned_runs(self) -> tuple[ToolCallRecord, ...]:
        """Close work left by a previous process without replaying effects."""

        return await self._write(self._recover_orphaned_runs_sync)

    async def recover_incomplete_tool_calls(self) -> tuple[ToolCallRecord, ...]:
        """Compatibility alias for the pre-Phase 8.1.1 store contract."""

        return await self.recover_orphaned_runs()

    def _recover_orphaned_runs_sync(self) -> tuple[ToolCallRecord, ...]:
        recovered: list[ToolCallRecord] = []
        now = datetime.now(timezone.utc)
        with self._transaction() as connection:
            connection.execute(
                """UPDATE runs SET status='interrupted',completed_at=?,
                cancel_reason='startup_orphan_recovery'
                WHERE status IN ('pending','running')""",
                (_dump_datetime(now),),
            )
            rows = connection.execute(
                """SELECT tc.* FROM tool_calls AS tc
                LEFT JOIN interactions AS i ON i.interaction_id=tc.interaction_id
                WHERE tc.status IN ('proposed','preparing','awaiting_interaction','running')
                AND NOT (
                    tc.status='awaiting_interaction' AND i.status='pending'
                )"""
            ).fetchall()
            for row in rows:
                current = _tool_call_from_row(row)
                target = (
                    ToolCallStatus.UNKNOWN
                    if current.status is ToolCallStatus.RUNNING
                    and current.dispatch_phase is DispatchPhase.ADAPTER_STARTED
                    and current.effect_kind not in {"none", "read"}
                    else ToolCallStatus.INTERRUPTED
                )
                error = {
                    "code": (
                        "run_recovered_unknown_effect"
                        if target is ToolCallStatus.UNKNOWN
                        else "run_recovered_interrupted"
                    ),
                    "category": "internal",
                    "safe_message": (
                        "The adapter may have started before the previous process stopped; "
                        "the action was not replayed."
                        if target is ToolCallStatus.UNKNOWN
                        else "The previous process stopped before this Tool call completed; "
                        "the action was not replayed."
                    ),
                    "repair_owner": "runtime",
                    "retry_policy": "never" if target is ToolCallStatus.UNKNOWN else "after_fact_change",
                }
                replacement = current.transition(target, now=now, error=error)
                connection.execute(
                    """UPDATE tool_calls SET status=?, error_json=?, completed_at=?,
                    record_revision=? WHERE part_id=?""",
                    (
                        target.value,
                        _dump_json(error),
                        _dump_datetime(now),
                        replacement.record_revision,
                        current.part_id,
                    ),
                )
                recovered.append(replacement)
            connection.execute(
                """UPDATE sessions SET status='open',
                phase=CASE WHEN EXISTS (
                    SELECT 1 FROM tool_calls tc
                    JOIN interactions i ON i.interaction_id=tc.interaction_id
                    WHERE tc.session_id=sessions.session_id
                    AND i.status='pending' AND tc.status='awaiting_interaction'
                ) THEN 'awaiting_interaction' ELSE 'discussion' END,
                revision=revision+1,updated_at=?
                WHERE status='running'
                   OR (status='open' AND phase='awaiting_interaction' AND NOT EXISTS (
                    SELECT 1 FROM tool_calls tc
                    JOIN interactions i ON i.interaction_id=tc.interaction_id
                    WHERE tc.session_id=sessions.session_id
                    AND i.status='pending' AND tc.status='awaiting_interaction'
                ))""",
                (_dump_datetime(now),),
            )
        return tuple(recovered)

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

    async def create_attachment(self, record: AttachmentRecord) -> None:
        await self._write(self._create_attachment_sync, record)

    def _create_attachment_sync(self, record: AttachmentRecord) -> None:
        with self._transaction() as connection:
            connection.execute(
                """INSERT INTO attachment_blobs(
                sha256, byte_count, storage_key, reference_count, created_at
                ) VALUES (?,?,?,?,?)
                ON CONFLICT(sha256) DO UPDATE SET reference_count=reference_count+1,
                delete_pending_at=NULL""",
                (
                    record.blob_sha256, record.byte_count, record.storage_key,
                    1, _dump_datetime(record.created_at),
                ),
            )
            # The upsert above inserts count=1 for a new blob and increments an
            # existing blob.  A failed attachment insert must roll back both.
            connection.execute(
                """INSERT INTO attachments(
                attachment_id, actor_id, draft_id, session_id, state,
                display_name, declared_media_type, sniffed_media_type, byte_count,
                blob_sha256, created_at, expires_at, claimed_at, source, idempotency_key
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    record.attachment_id, record.actor_id, record.draft_id,
                    record.session_id, record.state.value, record.display_name,
                    record.declared_media_type, record.sniffed_media_type,
                    record.byte_count, record.blob_sha256, _dump_datetime(record.created_at),
                    _dump_datetime(record.expires_at) if record.expires_at else None,
                    _dump_datetime(record.claimed_at) if record.claimed_at else None,
                    record.source, record.idempotency_key,
                ),
            )

    async def get_attachment(self, attachment_id: str) -> AttachmentRecord | None:
        return await self._read(self._get_attachment_sync, attachment_id)

    def _get_attachment_sync(self, attachment_id: str) -> AttachmentRecord | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT a.*, b.storage_key FROM attachments a "
                "JOIN attachment_blobs b ON b.sha256=a.blob_sha256 "
                "WHERE a.attachment_id=?", (attachment_id,),
            ).fetchone()
        return _attachment_from_row(row) if row is not None else None

    async def list_attachments(
        self, *, actor_id: str, draft_id: str | None = None, session_id: str | None = None,
        include_deleted: bool = False,
    ) -> tuple[AttachmentRecord, ...]:
        return await self._read(
            self._list_attachments_sync, actor_id, draft_id, session_id, include_deleted
        )

    def _list_attachments_sync(
        self, actor_id: str, draft_id: str | None, session_id: str | None,
        include_deleted: bool,
    ) -> tuple[AttachmentRecord, ...]:
        query = "SELECT a.*, b.storage_key FROM attachments a JOIN attachment_blobs b ON b.sha256=a.blob_sha256 WHERE a.actor_id=?"
        values: list[object] = [actor_id]
        if draft_id is not None:
            query += " AND a.draft_id=?"
            values.append(draft_id)
        if session_id is not None:
            query += " AND a.session_id=?"
            values.append(session_id)
        if not include_deleted:
            query += " AND a.state != 'deleted'"
        query += " ORDER BY a.created_at, a.attachment_id"
        with self._connection() as connection:
            rows = connection.execute(query, values).fetchall()
        return tuple(_attachment_from_row(row) for row in rows)

    async def release_staged_attachment(
        self, attachment_id: str, *, actor_id: str, now: datetime
    ) -> str | None:
        return await self._write(
            self._release_staged_attachment_sync, attachment_id, actor_id, now
        )

    def _release_staged_attachment_sync(
        self, attachment_id: str, actor_id: str, now: datetime
    ) -> str | None:
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT a.state, a.blob_sha256, b.storage_key FROM attachments a "
                "JOIN attachment_blobs b ON b.sha256=a.blob_sha256 "
                "WHERE a.attachment_id=? AND a.actor_id=?", (attachment_id, actor_id),
            ).fetchone()
            if row is None or row["state"] != AttachmentState.STAGED.value:
                return None
            connection.execute(
                "UPDATE attachments SET state='deleted', expires_at=?, claimed_at=NULL "
                "WHERE attachment_id=? AND actor_id=? AND state='staged'",
                (_dump_datetime(now), attachment_id, actor_id),
            )
            connection.execute(
                """UPDATE attachment_blobs SET reference_count=reference_count-1,
                delete_pending_at=CASE WHEN reference_count-1=0 THEN ? ELSE delete_pending_at END
                WHERE sha256=? AND reference_count>0""",
                (_dump_datetime(now), row["blob_sha256"]),
            )
            remaining = connection.execute(
                "SELECT reference_count FROM attachment_blobs WHERE sha256=?",
                (row["blob_sha256"],),
            ).fetchone()
            return str(row["storage_key"]) if remaining is not None and int(remaining["reference_count"]) == 0 else None

    async def expire_staged_attachments(self, *, now: datetime) -> tuple[str, ...]:
        return await self._write(self._expire_staged_attachments_sync, now)

    async def list_due_unreferenced_blobs(self, *, now: datetime) -> tuple[tuple[str, str], ...]:
        return await self._read(self._list_due_unreferenced_blobs_sync, now)

    def _list_due_unreferenced_blobs_sync(self, now: datetime) -> tuple[tuple[str, str], ...]:
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT sha256, storage_key FROM attachment_blobs
                WHERE reference_count=0 AND delete_pending_at IS NOT NULL AND delete_pending_at<=?""",
                (_dump_datetime(now),),
            ).fetchall()
        return tuple((str(row["sha256"]), str(row["storage_key"])) for row in rows)

    async def delete_unreferenced_blob(self, sha256: str) -> bool:
        return await self._write(self._delete_unreferenced_blob_sync, sha256)

    def _delete_unreferenced_blob_sync(self, sha256: str) -> bool:
        with self._transaction() as connection:
            result = connection.execute(
                "DELETE FROM attachment_blobs WHERE sha256=? AND reference_count=0",
                (sha256,),
            )
            return result.rowcount == 1

    async def create_project(self, record: ProjectRecord) -> None:
        await self._write(self._create_project_sync, record)

    def _create_project_sync(self, record: ProjectRecord) -> None:
        with self._transaction() as connection:
            connection.execute(
                "INSERT INTO projects "
                "(project_id, actor_id, display_name, workspace_root, status, revision, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (record.project_id, record.actor_id, record.display_name, record.workspace_root,
                 record.status.value, record.revision, _dump_datetime(record.created_at),
                 _dump_datetime(record.updated_at)),
            )

    async def get_project(self, project_id: str) -> ProjectRecord | None:
        return await self._read(self._get_project_sync, project_id)

    def _get_project_sync(self, project_id: str) -> ProjectRecord | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM projects WHERE project_id=?", (project_id,)
            ).fetchone()
        return _project_from_row(row) if row is not None else None

    async def list_projects(self, actor_id: str) -> tuple[ProjectRecord, ...]:
        return await self._read(self._list_projects_sync, actor_id)

    def _list_projects_sync(self, actor_id: str) -> tuple[ProjectRecord, ...]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM projects WHERE actor_id=? ORDER BY updated_at DESC, project_id",
                (actor_id,),
            ).fetchall()
        return tuple(_project_from_row(row) for row in rows)

    async def compare_and_set_project(
        self, record: ProjectRecord, *, expected_revision: int
    ) -> bool:
        return await self._write(self._cas_project_sync, record, expected_revision)

    def _cas_project_sync(self, record: ProjectRecord, expected_revision: int) -> bool:
        with self._transaction() as connection:
            result = connection.execute(
                "UPDATE projects SET display_name=?, status=?, revision=?, updated_at=? "
                "WHERE project_id=? AND actor_id=? AND revision=?",
                (record.display_name, record.status.value, record.revision,
                 _dump_datetime(record.updated_at), record.project_id, record.actor_id,
                 expected_revision),
            )
        return result.rowcount == 1

    async def delete_project(
        self, project_id: str, *, actor_id: str, expected_revision: int
    ) -> ProjectDeletionResult | None:
        return await self._write(
            self._delete_project_sync, project_id, actor_id, expected_revision
        )

    def _delete_project_sync(
        self, project_id: str, actor_id: str, expected_revision: int
    ) -> ProjectDeletionResult | None:
        now = datetime.now(timezone.utc)
        with self._transaction() as connection:
            project = connection.execute(
                "SELECT revision FROM projects WHERE project_id=? AND actor_id=?",
                (project_id, actor_id),
            ).fetchone()
            if project is None:
                return None
            if int(project["revision"]) != expected_revision:
                return None
            active = connection.execute(
                """SELECT 1 FROM sessions AS s
                LEFT JOIN runs AS r ON r.session_id=s.session_id
                WHERE s.project_id=?
                  AND (s.status='running' OR r.status IN ('pending','running'))
                LIMIT 1""",
                (project_id,),
            ).fetchone()
            if active is not None:
                raise ValueError("project_busy")
            session_rows = connection.execute(
                "SELECT session_id FROM sessions WHERE project_id=? ORDER BY session_id",
                (project_id,),
            ).fetchall()
            session_ids = tuple(str(row["session_id"]) for row in session_rows)
            if session_ids:
                placeholders = ",".join("?" for _ in session_ids)
                attachment_rows = connection.execute(
                    f"""SELECT attachment_id, blob_sha256 FROM attachments
                    WHERE session_id IN ({placeholders}) AND state='claimed'""",
                    session_ids,
                ).fetchall()
                for row in attachment_rows:
                    connection.execute(
                        "UPDATE attachments SET state='deleted' WHERE attachment_id=?",
                        (row["attachment_id"],),
                    )
                    connection.execute(
                        """UPDATE attachment_blobs SET reference_count=reference_count-1,
                        delete_pending_at=CASE WHEN reference_count-1=0 THEN ? ELSE delete_pending_at END
                        WHERE sha256=? AND reference_count>0""",
                        (_dump_datetime(now), row["blob_sha256"]),
                    )
                connection.execute(
                    f"DELETE FROM session_continuations WHERE new_session_id IN ({placeholders}) "
                    f"OR source_session_id IN ({placeholders})",
                    session_ids + session_ids,
                )
                connection.execute(
                    f"DELETE FROM cleanup_tombstones WHERE session_id IN ({placeholders})",
                    session_ids,
                )
            connection.execute(
                "DELETE FROM run_skill_snapshots WHERE project_id=?", (project_id,)
            )
            connection.execute(
                "DELETE FROM skill_enablements WHERE scope_kind='project' AND scope_key=?",
                (project_id,),
            )
            connection.execute("DELETE FROM sessions WHERE project_id=?", (project_id,))
            result = connection.execute(
                "DELETE FROM projects WHERE project_id=? AND actor_id=? AND revision=?",
                (project_id, actor_id, expected_revision),
            )
            if result.rowcount != 1:
                raise RuntimeError("Project disappeared during deletion")
        return ProjectDeletionResult(
            project_id=project_id, deleted_session_ids=session_ids
        )

    def _expire_staged_attachments_sync(self, now: datetime) -> tuple[str, ...]:
        removed: list[str] = []
        with self._transaction() as connection:
            rows = connection.execute(
                """SELECT a.attachment_id, a.blob_sha256, b.storage_key
                FROM attachments a JOIN attachment_blobs b ON b.sha256=a.blob_sha256
                WHERE a.state='staged' AND a.expires_at IS NOT NULL AND a.expires_at<=?""",
                (_dump_datetime(now),),
            ).fetchall()
            for row in rows:
                connection.execute(
                    "UPDATE attachments SET state='expired' WHERE attachment_id=? AND state='staged'",
                    (row["attachment_id"],),
                )
                connection.execute(
                    """UPDATE attachment_blobs SET reference_count=reference_count-1,
                    delete_pending_at=CASE WHEN reference_count-1=0 THEN ? ELSE delete_pending_at END
                    WHERE sha256=? AND reference_count>0""",
                    (_dump_datetime(now), row["blob_sha256"]),
                )
                remaining = connection.execute(
                    "SELECT reference_count FROM attachment_blobs WHERE sha256=?",
                    (row["blob_sha256"],),
                ).fetchone()
                if remaining is not None and int(remaining["reference_count"]) == 0:
                    removed.append(str(row["storage_key"]))
        return tuple(removed)

    async def get_attachment_by_idempotency(
        self, *, actor_id: str, draft_id: str, idempotency_key: str
    ) -> AttachmentRecord | None:
        return await self._read(
            self._get_attachment_by_idempotency_sync, actor_id, draft_id, idempotency_key
        )

    def _get_attachment_by_idempotency_sync(
        self, actor_id: str, draft_id: str, idempotency_key: str
    ) -> AttachmentRecord | None:
        with self._connection() as connection:
            row = connection.execute(
                """SELECT a.*, b.storage_key FROM attachments a
                JOIN attachment_blobs b ON b.sha256=a.blob_sha256
                WHERE a.actor_id=? AND a.draft_id=? AND a.idempotency_key=?""",
                (actor_id, draft_id, idempotency_key),
            ).fetchone()
        return _attachment_from_row(row) if row is not None else None

    async def update_run_attachment_snapshot(
        self,
        run_id: str,
        attachment_id: str,
        *,
        resolver_plan: str,
        visibility: str,
        provider_transport: str | None,
        prepared_sha256: str | None,
        derivative_id: str | None,
        result_code: str | None,
        prepared_at: datetime | None,
        model_capability_snapshot: Mapping[str, Any] | None = None,
    ) -> bool:
        return await self._write(
            self._update_run_attachment_snapshot_sync,
            run_id, attachment_id, resolver_plan, visibility, provider_transport,
            prepared_sha256, derivative_id, result_code, prepared_at,
            model_capability_snapshot,
        )

    def _update_run_attachment_snapshot_sync(
        self,
        run_id: str,
        attachment_id: str,
        resolver_plan: str,
        visibility: str,
        provider_transport: str | None,
        prepared_sha256: str | None,
        derivative_id: str | None,
        result_code: str | None,
        prepared_at: datetime | None,
        model_capability_snapshot: Mapping[str, Any] | None,
    ) -> bool:
        if resolver_plan not in {"direct_media", "provider_file", "text_extract", "reject"}:
            raise ValueError("invalid resolver_plan")
        if visibility not in {"direct", "extracted", "rejected"}:
            raise ValueError("invalid visibility")
        with self._transaction() as connection:
            values: tuple[Any, ...] = (
                resolver_plan, visibility, provider_transport, prepared_sha256,
                derivative_id, result_code, _dump_datetime(prepared_at) if prepared_at else None,
                _dump_json(model_capability_snapshot) if model_capability_snapshot is not None else None,
                run_id, attachment_id,
            )
            if model_capability_snapshot is None:
                result = connection.execute(
                    """UPDATE run_attachment_snapshots SET resolver_plan=?, visibility=?,
                    provider_transport=?, prepared_sha256=?, derivative_id=?, result_code=?, prepared_at=?
                    WHERE run_id=? AND attachment_id=?""",
                    values[:7] + values[8:],
                )
            else:
                result = connection.execute(
                    """UPDATE run_attachment_snapshots SET resolver_plan=?, visibility=?,
                    provider_transport=?, prepared_sha256=?, derivative_id=?, result_code=?, prepared_at=?,
                    model_capability_snapshot=? WHERE run_id=? AND attachment_id=?""",
                    values,
                )
            return result.rowcount == 1

    async def list_run_attachment_snapshots(self, run_id: str) -> tuple[Mapping[str, Any], ...]:
        return await self._read(self._list_run_attachment_snapshots_sync, run_id)

    def _list_run_attachment_snapshots_sync(self, run_id: str) -> tuple[Mapping[str, Any], ...]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM run_attachment_snapshots WHERE run_id=? ORDER BY attachment_id",
                (run_id,),
            ).fetchall()
        return tuple(dict(row) for row in rows)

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
                ("legacy_task_plans", "legacy_task_plan_count"),
                ("legacy_action_plans", "legacy_action_plan_count"),
                ("prepared_actions", "prepared_action_count"),
                ("interactions", "interaction_count"),
                ("task_records", "task_record_count"),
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
            attachment_usage = connection.execute(
                """SELECT COUNT(*) AS count, COALESCE(SUM(byte_count), 0) AS total
                FROM attachments WHERE session_id=? AND state != 'deleted'""",
                (session_id,),
            ).fetchone()
        return SessionStorageUsage(
            **counts, artifact_bytes=int(artifact_bytes["total"]),
            attachment_count=int(attachment_usage["count"]),
            attachment_bytes=int(attachment_usage["total"]),
        )

    @staticmethod
    def _migration_11(connection: sqlite3.Connection) -> None:
        """Close the 8.3 attachment snapshot contract.

        Existing rows remain auditable as ``pending`` only until the owning
        Run prepares them; new code must update them before issuing a model
        request.  The extra columns are nullable for backwards-compatible
        migration of historical runs.
        """
        columns = {
            str(row[1]) for row in connection.execute(
                "PRAGMA table_info(run_attachment_snapshots)"
            ).fetchall()
        }
        additions = (
            ("visibility", "TEXT"),
            ("provider_transport", "TEXT"),
            ("prepared_sha256", "TEXT"),
            ("derivative_id", "TEXT"),
            ("result_code", "TEXT"),
            ("prepared_at", "TEXT"),
        )
        for name, kind in additions:
            if name not in columns:
                connection.execute(
                    f"ALTER TABLE run_attachment_snapshots ADD COLUMN {name} {kind}"
                )

    @staticmethod
    def _migration_12(connection: sqlite3.Connection) -> None:
        """Add project identity and give every legacy Session its own project."""
        # Scope kind is part of the persisted contract. Rebuild the small
        # enablement table so old workspace rows remain intact while project
        # overrides become a first-class scope.
        if connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='skill_enablements'"
        ).fetchone() is not None:
            connection.execute("ALTER TABLE skill_enablements RENAME TO skill_enablements_v11")
            connection.executescript(
                """
                CREATE TABLE skill_enablements (
                    skill_id TEXT NOT NULL REFERENCES skill_packages(skill_id),
                    scope_kind TEXT NOT NULL CHECK(scope_kind IN ('global','workspace','project')),
                    scope_key TEXT NOT NULL,
                    workspace_root TEXT,
                    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
                    revision INTEGER NOT NULL CHECK(revision >= 1),
                    updated_at TEXT NOT NULL,
                    reason TEXT,
                    PRIMARY KEY(skill_id, scope_kind, scope_key),
                    CHECK((scope_kind='global' AND scope_key='__global__' AND workspace_root IS NULL)
                       OR (scope_kind='workspace' AND workspace_root IS NOT NULL)
                       OR (scope_kind='project' AND workspace_root IS NULL))
                );
                INSERT INTO skill_enablements
                SELECT skill_id, scope_kind, scope_key, workspace_root, enabled, revision, updated_at, reason
                FROM skill_enablements_v11;
                DROP TABLE skill_enablements_v11;
                """
            )
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS projects (
                project_id TEXT PRIMARY KEY,
                actor_id TEXT NOT NULL,
                display_name TEXT NOT NULL,
                workspace_root TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('active','archived')),
                revision INTEGER NOT NULL CHECK(revision >= 1),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        connection.executescript(
            """
            DROP TRIGGER IF EXISTS sessions_project_insert_guard;
            DROP TRIGGER IF EXISTS sessions_project_update_guard;
            """
        )
        SQLiteSessionStore._complete_project_identity_migration(connection)

    @staticmethod
    def _complete_project_identity_migration(connection: sqlite3.Connection) -> None:
        columns = {str(row[1]) for row in connection.execute("PRAGMA table_info(sessions)")}
        if "project_id" not in columns:
            connection.execute("ALTER TABLE sessions ADD COLUMN project_id TEXT")
        rows = connection.execute(
            "SELECT session_id, actor_id, workspace_root, created_at, updated_at, project_id "
            "FROM sessions ORDER BY created_at, session_id"
        ).fetchall()
        for row in rows:
            if row[5] is not None:
                continue
            project_id = f"p-legacy-{row[0]}"
            connection.execute(
                "INSERT OR IGNORE INTO projects "
                "(project_id, actor_id, display_name, workspace_root, status, revision, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 'active', 1, ?, ?)",
                (project_id, row[1], Path(row[2]).name or "Legacy project", row[2], row[3], row[4]),
            )
            connection.execute(
                "UPDATE sessions SET project_id=? WHERE session_id=?", (project_id, row[0])
            )
        workspace_rows = connection.execute(
            "SELECT skill_id, scope_key, enabled, revision, updated_at, reason "
            "FROM skill_enablements WHERE scope_kind='workspace'"
        ).fetchall()
        for skill_id, scope_key, enabled, revision, updated_at, reason in workspace_rows:
            matches = [item for item in connection.execute(
                "SELECT project_id, workspace_root FROM projects"
            ).fetchall() if os.path.normcase(str(item[1])) == os.path.normcase(str(scope_key))]
            for match in matches:
                connection.execute(
                    "INSERT OR IGNORE INTO skill_enablements "
                    "(skill_id, scope_kind, scope_key, workspace_root, enabled, revision, updated_at, reason) "
                    "VALUES (?, 'project', ?, NULL, ?, ?, ?, ?)",
                    (skill_id, match[0], enabled, revision, updated_at, reason),
                )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_projects_actor_updated "
            "ON projects(actor_id, updated_at DESC, project_id)"
        )

    @staticmethod
    def _migration_13(connection: sqlite3.Connection) -> None:
        """Finish the Project cutover with relational, project-only scopes."""
        missing = connection.execute(
            """SELECT s.session_id FROM sessions AS s
            LEFT JOIN projects AS p ON p.project_id=s.project_id
              AND p.actor_id=s.actor_id AND p.workspace_root=s.workspace_root
            WHERE s.project_id IS NULL OR p.project_id IS NULL LIMIT 1"""
        ).fetchone()
        if missing is not None:
            raise SessionStoreSchemaError("Session cannot be migrated to a Project relation")
        connection.executescript(
            """
            DROP TRIGGER IF EXISTS sessions_project_insert_guard;
            DROP TRIGGER IF EXISTS sessions_project_update_guard;
            CREATE UNIQUE INDEX IF NOT EXISTS uq_projects_identity_snapshot
              ON projects(project_id, actor_id, workspace_root);

            CREATE TABLE sessions_v13 (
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
                usage_json TEXT NOT NULL,
                project_id TEXT NOT NULL,
                FOREIGN KEY(project_id, actor_id, workspace_root)
                  REFERENCES projects(project_id, actor_id, workspace_root)
                  ON UPDATE RESTRICT ON DELETE RESTRICT
            );
            INSERT INTO sessions_v13
            SELECT session_id, actor_id, environment_id, agent_id, agent_version,
              workflow_id, workflow_version, prompt_version, model_id,
              tool_names_json, policy_version, status, phase, mode, workspace_root,
              machine_scope_json, scope_revision, config_revision, revision,
              created_at, updated_at, expires_at, usage_json, project_id
            FROM sessions;
            DROP TABLE sessions;
            ALTER TABLE sessions_v13 RENAME TO sessions;

            CREATE TABLE skill_enablements_v13 (
                skill_id TEXT NOT NULL REFERENCES skill_packages(skill_id),
                scope_kind TEXT NOT NULL CHECK(scope_kind IN ('global','project')),
                scope_key TEXT NOT NULL,
                enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
                revision INTEGER NOT NULL CHECK(revision >= 1),
                updated_at TEXT NOT NULL,
                reason TEXT,
                PRIMARY KEY(skill_id, scope_kind, scope_key),
                CHECK((scope_kind='global' AND scope_key='__global__')
                   OR (scope_kind='project' AND scope_key != '__global__'))
            );
            INSERT INTO skill_enablements_v13(
                skill_id, scope_kind, scope_key, enabled, revision, updated_at, reason
            )
            SELECT skill_id, scope_kind, scope_key, enabled, revision, updated_at, reason
            FROM skill_enablements
            WHERE scope_kind IN ('global','project');
            DROP TABLE skill_enablements;
            ALTER TABLE skill_enablements_v13 RENAME TO skill_enablements;

            CREATE TABLE run_skill_snapshots_v13 (
                run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                skill_id TEXT NOT NULL REFERENCES skill_packages(skill_id),
                content_sha256 TEXT NOT NULL,
                display_name TEXT NOT NULL,
                version TEXT,
                description TEXT NOT NULL,
                scope_kind TEXT NOT NULL CHECK(scope_kind IN ('global','project')),
                project_id TEXT REFERENCES projects(project_id) ON DELETE RESTRICT,
                selected_by_user INTEGER NOT NULL CHECK(selected_by_user IN (0,1)),
                catalog_position INTEGER NOT NULL,
                PRIMARY KEY(run_id, skill_id),
                CHECK((scope_kind='global' AND project_id IS NULL)
                   OR (scope_kind='project' AND project_id IS NOT NULL))
            );
            INSERT INTO run_skill_snapshots_v13(
                run_id, skill_id, content_sha256, display_name, version, description,
                scope_kind, project_id, selected_by_user, catalog_position
            )
            SELECT rss.run_id, rss.skill_id, rss.content_sha256, rss.display_name,
              rss.version, rss.description,
              CASE WHEN rss.scope_kind='global' THEN 'global' ELSE 'project' END,
              CASE WHEN rss.scope_kind='global' THEN NULL ELSE s.project_id END,
              rss.selected_by_user, rss.catalog_position
            FROM run_skill_snapshots AS rss
            JOIN runs AS r ON r.run_id=rss.run_id
            JOIN sessions AS s ON s.session_id=r.session_id;
            DROP TABLE run_skill_snapshots;
            ALTER TABLE run_skill_snapshots_v13 RENAME TO run_skill_snapshots;
            """
        )

    @staticmethod
    def _migration_14(connection: sqlite3.Connection) -> None:
        """Make the Session identity snapshot immutable after creation.

        The relational foreign key proves that a snapshot is valid, but it does
        not by itself prevent a valid Session from being moved between two
        Projects that share an actor and directory. This trigger protects the
        invariant for every SQLite writer, not just the application CAS path.
        """
        connection.executescript(
            """
            CREATE TRIGGER sessions_identity_update_guard
            BEFORE UPDATE OF actor_id, environment_id, project_id, workspace_root ON sessions
            WHEN OLD.actor_id != NEW.actor_id
              OR OLD.environment_id != NEW.environment_id
              OR OLD.project_id != NEW.project_id
              OR OLD.workspace_root != NEW.workspace_root
            BEGIN
                SELECT RAISE(ABORT, 'session identity fields are immutable');
            END;
            """
        )

    @staticmethod
    def _migration_15(connection: sqlite3.Connection) -> None:
        """Persist generic context state and plugin event delivery facts."""
        connection.executescript(
            """
            CREATE TABLE session_working_summaries (
                session_id TEXT PRIMARY KEY REFERENCES sessions(session_id) ON DELETE CASCADE,
                content TEXT NOT NULL,
                last_summarized_message_id TEXT,
                tokens_at_last_success INTEGER NOT NULL CHECK(tokens_at_last_success >= 0),
                tool_call_cursor TEXT,
                revision INTEGER NOT NULL CHECK(revision >= 1),
                lease_owner TEXT,
                lease_expires_at TEXT
            );
            CREATE TABLE runtime_events (
                run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                sequence INTEGER NOT NULL CHECK(sequence >= 1),
                event_type TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                occurred_at TEXT NOT NULL,
                PRIMARY KEY(run_id, sequence)
            );
            CREATE TABLE runtime_event_delivery_outbox (
                run_id TEXT NOT NULL,
                sequence INTEGER NOT NULL,
                subscription_id TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('pending','retry','leased','delivered','dead_letter')),
                attempts INTEGER NOT NULL CHECK(attempts >= 0),
                next_attempt_at TEXT NOT NULL,
                lease_owner TEXT,
                lease_expires_at TEXT,
                delivered_at TEXT,
                last_error_code TEXT,
                PRIMARY KEY(run_id, sequence, subscription_id),
                FOREIGN KEY(run_id, sequence) REFERENCES runtime_events(run_id, sequence)
                    ON DELETE CASCADE
            );
            CREATE INDEX idx_runtime_event_delivery_ready
                ON runtime_event_delivery_outbox(status, next_attempt_at, lease_expires_at);
            """
        )

    @staticmethod
    def _migration_16(connection: sqlite3.Connection) -> None:
        """Persist compaction telemetry separately from the replay message."""
        connection.executescript(
            """
            CREATE TABLE context_compactions (
                compaction_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
                run_id TEXT REFERENCES runs(run_id) ON DELETE SET NULL,
                message_id TEXT NOT NULL REFERENCES messages(message_id) ON DELETE CASCADE,
                strategy TEXT NOT NULL,
                trigger TEXT NOT NULL,
                coverage_start_message_id TEXT NOT NULL,
                coverage_end_message_id TEXT NOT NULL,
                tail_start_message_id TEXT NOT NULL,
                before_tokens INTEGER NOT NULL CHECK(before_tokens >= 0),
                after_tokens INTEGER NOT NULL CHECK(after_tokens >= 0),
                recovery_material_json TEXT NOT NULL,
                failure_reason TEXT,
                created_at TEXT NOT NULL,
                prompt_id TEXT NOT NULL DEFAULT '',
                prompt_runtime_version TEXT NOT NULL DEFAULT '',
                prompt_runtime_sha256 TEXT NOT NULL DEFAULT '',
                UNIQUE(message_id)
            );
            CREATE INDEX idx_context_compactions_session
                ON context_compactions(session_id, created_at);
            """
        )

    @staticmethod
    def _migration_17(connection: sqlite3.Connection) -> None:
        """Persist generic per-Session plugin restrictions."""
        columns = {
            str(row["name"])
            for row in connection.execute("PRAGMA table_info(sessions)")
        }
        if "disabled_plugin_ids_json" not in columns:
            connection.execute(
                "ALTER TABLE sessions ADD COLUMN disabled_plugin_ids_json TEXT NOT NULL DEFAULT '[]'"
            )

    @staticmethod
    def _migration_18(connection: sqlite3.Connection) -> None:
        """Attach immutable prompt provenance to compaction telemetry."""
        columns = {
            str(row["name"])
            for row in connection.execute("PRAGMA table_info(context_compactions)")
        }
        for column in (
            "prompt_id", "prompt_runtime_version", "prompt_runtime_sha256",
        ):
            if column not in columns:
                connection.execute(
                    f"ALTER TABLE context_compactions ADD COLUMN {column} TEXT NOT NULL DEFAULT ''"
                )

    @staticmethod
    def _migration_19(connection: sqlite3.Connection) -> None:
        """Persist per-Session automatic compaction circuit state."""
        columns = {
            str(row["name"])
            for row in connection.execute("PRAGMA table_info(sessions)")
        }
        if "compaction_failure_count" not in columns:
            connection.execute(
                "ALTER TABLE sessions ADD COLUMN compaction_failure_count INTEGER NOT NULL DEFAULT 0"
            )
        if "auto_compaction_circuit_open" not in columns:
            connection.execute(
                "ALTER TABLE sessions ADD COLUMN auto_compaction_circuit_open INTEGER NOT NULL DEFAULT 0"
            )

    @staticmethod
    def _migration_20(connection: sqlite3.Connection) -> None:
        """Preserve pre-Phase 10 Sessions as replayable, non-executable history."""

        connection.execute(
            """UPDATE sessions SET status='historical', phase='discussion',
            revision=revision+1, updated_at=?
            WHERE status != 'closed'""",
            (_dump_datetime(datetime.now(timezone.utc)),),
        )

    @staticmethod
    def _migration_21(connection: sqlite3.Connection) -> None:
        """Create the single source of truth for Phase 10 managed SSH assets."""

        connection.executescript(
            """
            CREATE TABLE managed_hosts (
                machine_id TEXT PRIMARY KEY,
                display_name TEXT NOT NULL,
                address TEXT NOT NULL,
                port INTEGER NOT NULL,
                username TEXT NOT NULL,
                working_directory TEXT NOT NULL,
                role TEXT,
                labels_json TEXT NOT NULL,
                credential_ref TEXT NOT NULL,
                credential_version INTEGER NOT NULL CHECK(credential_version >= 1),
                connect_timeout_seconds REAL NOT NULL,
                command_timeout_seconds REAL NOT NULL,
                status TEXT NOT NULL,
                revision INTEGER NOT NULL CHECK(revision >= 1),
                host_key_status TEXT NOT NULL,
                host_key_algorithm TEXT,
                host_key_fingerprint TEXT,
                reachability TEXT NOT NULL,
                last_checked_at TEXT,
                safe_error_code TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE UNIQUE INDEX managed_hosts_address_identity
                ON managed_hosts(address, port, username) WHERE status='active';
            CREATE TABLE managed_host_groups (
                group_id TEXT PRIMARY KEY,
                display_name TEXT NOT NULL,
                revision INTEGER NOT NULL CHECK(revision >= 1),
                updated_at TEXT NOT NULL
            );
            CREATE TABLE managed_host_group_members (
                group_id TEXT NOT NULL REFERENCES managed_host_groups(group_id) ON DELETE CASCADE,
                machine_id TEXT NOT NULL REFERENCES managed_hosts(machine_id),
                position INTEGER NOT NULL,
                PRIMARY KEY(group_id, machine_id)
            );
            CREATE TABLE project_server_scopes (
                project_id TEXT PRIMARY KEY REFERENCES projects(project_id) ON DELETE CASCADE,
                revision INTEGER NOT NULL CHECK(revision >= 1),
                machine_ids_json TEXT NOT NULL,
                sources_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE session_server_scopes (
                session_id TEXT PRIMARY KEY REFERENCES sessions(session_id) ON DELETE CASCADE,
                revision INTEGER NOT NULL CHECK(revision >= 1),
                source_project_scope_revision INTEGER NOT NULL CHECK(source_project_scope_revision >= 1),
                machine_ids_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE managed_host_health_events (
                event_id TEXT PRIMARY KEY,
                machine_id TEXT NOT NULL REFERENCES managed_hosts(machine_id),
                reachability TEXT NOT NULL,
                safe_error_code TEXT,
                observed_key_algorithm TEXT,
                observed_key_fingerprint TEXT,
                checked_at TEXT NOT NULL
            );
            CREATE INDEX idx_managed_host_health_events_machine
                ON managed_host_health_events(machine_id, checked_at DESC);
            """
        )

    @staticmethod
    def _migration_22(connection: sqlite3.Connection) -> None:
        """Persist Phase 11 model-provider configuration without API keys."""

        connection.executescript(
            """
            CREATE TABLE model_providers (
                provider_id TEXT PRIMARY KEY,
                display_name TEXT NOT NULL,
                protocol TEXT NOT NULL,
                base_url TEXT,
                credential_ref TEXT,
                credential_version INTEGER,
                auth_mode TEXT NOT NULL,
                status TEXT NOT NULL,
                origin TEXT NOT NULL,
                revision INTEGER NOT NULL CHECK(revision >= 1),
                last_test_json TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                CHECK((credential_ref IS NULL) = (credential_version IS NULL))
            );
            CREATE TABLE model_profiles (
                profile_id TEXT PRIMARY KEY,
                provider_id TEXT NOT NULL REFERENCES model_providers(provider_id),
                kind TEXT NOT NULL,
                display_name TEXT NOT NULL,
                request_model_id TEXT NOT NULL,
                capabilities_json TEXT NOT NULL,
                enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
                is_default INTEGER NOT NULL CHECK(is_default IN (0,1)),
                status TEXT NOT NULL,
                origin TEXT NOT NULL,
                revision INTEGER NOT NULL CHECK(revision >= 1),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE UNIQUE INDEX model_profiles_active_request_identity
                ON model_profiles(provider_id, kind, request_model_id)
                WHERE status='active';
            CREATE TABLE model_config_state (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                state TEXT NOT NULL,
                default_chat_profile_id TEXT REFERENCES model_profiles(profile_id),
                active_embedding_profile_id TEXT REFERENCES model_profiles(profile_id),
                pending_embedding_profile_id TEXT REFERENCES model_profiles(profile_id),
                directory_revision INTEGER NOT NULL,
                error_summary TEXT
            );
            CREATE TABLE model_config_operations (
                operation_id TEXT PRIMARY KEY,
                request_hash TEXT NOT NULL,
                stage TEXT NOT NULL,
                result_json TEXT,
                old_credential_ref TEXT,
                new_credential_ref TEXT,
                recovery_status TEXT NOT NULL,
                completed_at TEXT
            );
            CREATE TABLE model_config_migrations (
                migration_version INTEGER PRIMARY KEY,
                source_summary TEXT NOT NULL,
                result TEXT NOT NULL,
                failure_code TEXT,
                completed_at TEXT NOT NULL
            );
            CREATE TABLE run_model_snapshots (
                run_id TEXT PRIMARY KEY REFERENCES runs(run_id) ON DELETE CASCADE,
                profile_id TEXT,
                provider_revision INTEGER,
                profile_revision INTEGER,
                display_name TEXT NOT NULL,
                request_model_id TEXT NOT NULL,
                protocol TEXT NOT NULL,
                endpoint_summary TEXT,
                capabilities_json TEXT NOT NULL
            );
            """
        )
        session_columns = {str(row["name"]) for row in connection.execute("PRAGMA table_info(sessions)")}
        if "model_profile_id" not in session_columns:
            connection.execute("ALTER TABLE sessions ADD COLUMN model_profile_id TEXT")
        run_columns = {str(row["name"]) for row in connection.execute("PRAGMA table_info(runs)")}
        if "model_profile_id" not in run_columns:
            connection.execute("ALTER TABLE runs ADD COLUMN model_profile_id TEXT")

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
                "prepared_actions",
                "governance_decisions",
                "interactions",
                "verification_facts",
                "receipts",
                "task_records",
                "legacy_task_plans",
                "legacy_action_plans",
                "authorizations",
                "reusable_grants",
                "artifacts",
                "session_working_summaries",
                "context_compactions",
            ):
                rows = connection.execute(
                    f"SELECT * FROM {table} WHERE session_id=? ORDER BY rowid",
                    (session_id,),
                ).fetchall()
                result[table] = [_export_row(row) for row in rows]
            runs = tuple(item["run_id"] for item in connection.execute(
                "SELECT run_id FROM runs WHERE session_id=?", (session_id,)
            ).fetchall())
            if runs:
                placeholders = ",".join("?" for _ in runs)
                result["runtime_events"] = [_export_row(row) for row in connection.execute(
                    f"SELECT * FROM runtime_events WHERE run_id IN ({placeholders}) ORDER BY occurred_at,run_id,sequence",
                    runs,
                ).fetchall()]
                result["runtime_event_delivery_outbox"] = [_export_row(row) for row in connection.execute(
                    f"SELECT * FROM runtime_event_delivery_outbox WHERE run_id IN ({placeholders}) ORDER BY run_id,sequence,subscription_id",
                    runs,
                ).fetchall()]
            else:
                result["runtime_events"] = []
                result["runtime_event_delivery_outbox"] = []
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
            attachment_rows = connection.execute(
                "SELECT attachment_id, blob_sha256 FROM attachments WHERE session_id=? AND state='claimed'",
                (session_id,),
            ).fetchall()
            for row in attachment_rows:
                connection.execute(
                    "UPDATE attachments SET state='deleted' WHERE attachment_id=?",
                    (row["attachment_id"],),
                )
                connection.execute(
                    """UPDATE attachment_blobs SET reference_count=reference_count-1,
                    delete_pending_at=CASE WHEN reference_count-1=0 THEN ? ELSE delete_pending_at END
                    WHERE sha256=? AND reference_count>0""",
                    (_dump_datetime(now), row["blob_sha256"]),
                )
            connection.execute(
                "DELETE FROM sessions WHERE session_id=?", (session_id,)
            )
            connection.execute(
                """UPDATE cleanup_tombstones SET completed_at=?
                WHERE session_id=? AND completed_at IS NULL""",
                (_dump_datetime(now), session_id),
            )
            return True

    # Skill registry -----------------------------------------------------
    # These methods deliberately live in the existing Session database so
    # package lifecycle and Run provenance share one authoritative store.

    async def create_skill_import(self, record: SkillImport) -> None:
        await self._write(self._create_skill_import_sync, record)

    def _create_skill_import_sync(self, record: SkillImport) -> None:
        with self._transaction() as connection:
            connection.execute(
                """INSERT INTO skill_imports(
                import_id, archive_sha256, state, preview_json, warning_codes_json,
                error_code, created_at, expires_at, confirmed_at, skill_id
                ) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                _skill_import_values(record),
            )

    async def update_skill_import_preview(
        self, import_id: str, *, archive_sha256: str, preview: dict[str, Any],
        warning_codes: tuple[str, ...],
    ) -> None:
        await self._write(
            self._update_skill_import_preview_sync, import_id, archive_sha256,
            preview, warning_codes,
        )

    def _update_skill_import_preview_sync(
        self, import_id: str, archive_sha256: str, preview: dict[str, Any],
        warning_codes: tuple[str, ...],
    ) -> None:
        with self._transaction() as connection:
            result = connection.execute(
                """UPDATE skill_imports SET archive_sha256=?, state='previewed',
                preview_json=?, warning_codes_json=?, error_code=NULL
                WHERE import_id=? AND state='staged'""",
                (archive_sha256, _dump_json(preview), _dump_json(warning_codes), import_id),
            )
            if result.rowcount != 1:
                raise ValueError("import_not_previewable")

    async def record_skill_import_archive(self, import_id: str, archive_sha256: str) -> None:
        await self._write(self._record_skill_import_archive_sync, import_id, archive_sha256)

    def _record_skill_import_archive_sync(self, import_id: str, archive_sha256: str) -> None:
        with self._transaction() as connection:
            result = connection.execute(
                """UPDATE skill_imports SET archive_sha256=?
                WHERE import_id=? AND state='staged'""",
                (archive_sha256, import_id),
            )
            if result.rowcount != 1:
                raise ValueError("import_not_previewable")

    async def reject_skill_import(self, import_id: str, code: str) -> None:
        await self._write(self._reject_skill_import_sync, import_id, code)

    def _reject_skill_import_sync(self, import_id: str, code: str) -> None:
        with self._transaction() as connection:
            connection.execute(
                """UPDATE skill_imports SET state='rejected', error_code=?
                WHERE import_id=? AND state IN ('staged','previewed')""",
                (code, import_id),
            )

    async def get_skill_import(self, import_id: str) -> SkillImport | None:
        return await self._read(self._get_skill_import_sync, import_id)

    def _get_skill_import_sync(self, import_id: str) -> SkillImport | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM skill_imports WHERE import_id=?", (import_id,)
            ).fetchone()
        return _skill_import_from_row(row) if row is not None else None

    async def expire_skill_imports(self, now: datetime) -> tuple[str, ...]:
        return await self._write(self._expire_skill_imports_sync, now)

    def _expire_skill_imports_sync(self, now: datetime) -> tuple[str, ...]:
        with self._transaction() as connection:
            rows = connection.execute(
                """SELECT import_id FROM skill_imports
                WHERE state IN ('staged','previewed') AND expires_at <= ?""",
                (_dump_datetime(now),),
            ).fetchall()
            connection.execute(
                """UPDATE skill_imports SET state='expired', error_code='import_expired'
                WHERE state IN ('staged','previewed') AND expires_at <= ?""",
                (_dump_datetime(now),),
            )
        return tuple(str(row["import_id"]) for row in rows)

    async def cancel_skill_import(self, import_id: str) -> bool:
        return await self._write(self._cancel_skill_import_sync, import_id)

    def _cancel_skill_import_sync(self, import_id: str) -> bool:
        with self._transaction() as connection:
            result = connection.execute(
                """UPDATE skill_imports SET state='cancelled'
                WHERE import_id=? AND state IN ('staged','previewed')""",
                (import_id,),
            )
            return result.rowcount == 1

    async def get_skill_package_by_hash(self, content_sha256: str) -> SkillPackage | None:
        return await self._read(self._get_skill_package_by_hash_sync, content_sha256)

    def _get_skill_package_by_hash_sync(self, content_sha256: str) -> SkillPackage | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM skill_packages WHERE content_sha256=?", (content_sha256,)
            ).fetchone()
        return _skill_package_from_row(row) if row is not None else None

    async def get_skill_package(self, skill_id: str) -> SkillPackage | None:
        return await self._read(self._get_skill_package_sync, skill_id)

    def _get_skill_package_sync(self, skill_id: str) -> SkillPackage | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM skill_packages WHERE skill_id=?", (skill_id,)
            ).fetchone()
        return _skill_package_from_row(row) if row is not None else None

    async def list_skill_packages(self) -> tuple[SkillPackage, ...]:
        return await self._read(self._list_skill_packages_sync)

    def _list_skill_packages_sync(self) -> tuple[SkillPackage, ...]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM skill_packages ORDER BY display_name COLLATE NOCASE, skill_id"
            ).fetchall()
        return tuple(_skill_package_from_row(row) for row in rows)

    async def install_skill_import(
        self, import_id: str, package: SkillPackage | None, *, now: datetime
    ) -> SkillPackage:
        return await self._write(self._install_skill_import_sync, import_id, package, now)

    def _install_skill_import_sync(
        self, import_id: str, package: SkillPackage | None, now: datetime
    ) -> SkillPackage:
        with self._transaction() as connection:
            item = connection.execute(
                "SELECT * FROM skill_imports WHERE import_id=?", (import_id,)
            ).fetchone()
            if item is None:
                raise ValueError("import_not_found")
            if item["state"] == "installed":
                row = connection.execute(
                    "SELECT * FROM skill_packages WHERE skill_id=?", (item["skill_id"],)
                ).fetchone()
                if row is None:
                    raise ValueError("installed_package_missing")
                return _skill_package_from_row(row)
            if item["state"] != "previewed":
                raise ValueError("import_not_confirmable")
            if package is not None:
                existing = connection.execute(
                    "SELECT retired_at FROM skill_packages WHERE skill_id=?", (package.skill_id,)
                ).fetchone()
                if existing is not None:
                    if existing["retired_at"] is None:
                        raise ValueError("skill_already_installed")
                    connection.execute(
                        """UPDATE skill_packages SET content_sha256=?, archive_sha256=?,
                        display_name=?, description=?, version=?, manifest_json=?,
                        metadata_warning_codes_json=?, files_json=?, revision=?,
                        installed_at=?, retired_at=NULL WHERE skill_id=?""",
                        (
                            package.content_sha256, package.archive_sha256, package.display_name,
                            package.description, package.version, _dump_json(package.manifest),
                            _dump_json(list(package.metadata_warning_codes)), _dump_json(list(package.files)),
                            package.revision, _dump_datetime(package.installed_at), package.skill_id,
                        ),
                    )
                else:
                    connection.execute(
                        """INSERT INTO skill_packages(
                        skill_id, content_sha256, archive_sha256, display_name, description,
                        version, manifest_json, metadata_warning_codes_json, files_json,
                        revision, installed_at, retired_at
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                        _skill_package_values(package),
                    )
                row = connection.execute(
                    "SELECT * FROM skill_packages WHERE skill_id=?", (package.skill_id,)
                ).fetchone()
            else:
                preview = json.loads(item["preview_json"] or "{}")
                row = connection.execute(
                    "SELECT * FROM skill_packages WHERE content_sha256=?",
                    (preview.get("content_sha256"),),
                ).fetchone()
            if row is None:
                raise ValueError("package_missing")
            result = connection.execute(
                """UPDATE skill_imports SET state='installed', confirmed_at=?, skill_id=?,
                error_code=NULL WHERE import_id=? AND state='previewed'""",
                (_dump_datetime(now), row["skill_id"], import_id),
            )
            if result.rowcount != 1:
                raise ValueError("import_not_confirmable")
            return _skill_package_from_row(row)

    async def replace_skill_enablements(
        self, skill_id: str, *, global_enabled: bool, global_revision: int,
        project_enablements: tuple[tuple[str, bool, int], ...],
        reason: str | None, now: datetime,
    ) -> tuple[dict[str, Any], ...]:
        return await self._write(
            self._replace_skill_enablements_sync,
            skill_id,
            global_enabled,
            global_revision,
            project_enablements,
            reason,
            now,
        )

    def _replace_skill_enablements_sync(
        self, skill_id: str, global_enabled: bool, global_revision: int,
        project_enablements: tuple[tuple[str, bool, int], ...],
        reason: str | None, now: datetime,
    ) -> tuple[dict[str, Any], ...]:
        """Commit one complete enablement snapshot, or leave it unchanged."""
        updated: list[dict[str, Any]] = []
        with self._transaction() as connection:
            package = connection.execute(
                "SELECT retired_at FROM skill_packages WHERE skill_id=?", (skill_id,)
            ).fetchone()
            if package is None:
                raise ValueError("skill_missing")
            if package["retired_at"] is not None and (
                global_enabled or any(enabled for _, enabled, _ in project_enablements)
            ):
                raise ValueError("skill_retired")

            records = (("global", "__global__", global_enabled, global_revision), *(
                ("project", project_id, enabled, revision)
                for project_id, enabled, revision in project_enablements
            ))
            for scope_kind, scope_key, enabled, expected_revision in records:
                row = connection.execute(
                    "SELECT revision FROM skill_enablements "
                    "WHERE skill_id=? AND scope_kind=? AND scope_key=?",
                    (skill_id, scope_kind, scope_key),
                ).fetchone()
                current_revision = int(row["revision"]) if row is not None else 0
                if current_revision != expected_revision:
                    raise ValueError("stale_revision")

            for scope_kind, scope_key, enabled, expected_revision in records:
                next_revision = expected_revision + 1
                if expected_revision == 0:
                    connection.execute(
                        """INSERT INTO skill_enablements(
                        skill_id, scope_kind, scope_key, enabled, revision, updated_at, reason
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                        (skill_id, scope_kind, scope_key, int(enabled), next_revision,
                         _dump_datetime(now), reason),
                    )
                else:
                    result = connection.execute(
                        """UPDATE skill_enablements SET enabled=?, revision=?, updated_at=?, reason=?
                        WHERE skill_id=? AND scope_kind=? AND scope_key=? AND revision=?""",
                        (int(enabled), next_revision, _dump_datetime(now), reason, skill_id,
                         scope_kind, scope_key, expected_revision),
                    )
                    if result.rowcount != 1:
                        raise ValueError("stale_revision")
                updated.append({
                    "scope_kind": scope_kind,
                    "project_id": scope_key if scope_kind == "project" else None,
                    "enabled": enabled,
                    "revision": next_revision,
                })
        return tuple(updated)

    async def retire_skill(
        self, skill_id: str, *, expected_revision: int, reason: str | None,
        now: datetime,
    ) -> SkillPackage | None:
        return await self._write(
            self._retire_skill_sync, skill_id, expected_revision, reason, now
        )

    async def delete_skill(
        self, skill_id: str, *, expected_revision: int, now: datetime,
    ) -> SkillPackage | None:
        return await self._write(
            self._delete_skill_sync, skill_id, expected_revision, now
        )

    def _delete_skill_sync(
        self, skill_id: str, expected_revision: int, now: datetime,
    ) -> SkillPackage | None:
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT * FROM skill_packages WHERE skill_id=?", (skill_id,)
            ).fetchone()
            if row is None:
                return None
            if int(row["revision"]) != expected_revision:
                raise ValueError("stale_revision")
            enabled = connection.execute(
                """SELECT 1 FROM skill_enablements
                WHERE skill_id=? AND enabled=1 LIMIT 1""",
                (skill_id,),
            ).fetchone()
            if enabled is not None:
                raise ValueError("skill_enabled")
            if row["retired_at"] is None:
                connection.execute(
                    """UPDATE skill_packages SET retired_at=?, revision=revision+1
                    WHERE skill_id=? AND revision=?""",
                    (_dump_datetime(now), skill_id, expected_revision),
                )
                row = connection.execute(
                    "SELECT * FROM skill_packages WHERE skill_id=?", (skill_id,)
                ).fetchone()
            return _skill_package_from_row(row)

    def _retire_skill_sync(
        self, skill_id: str, expected_revision: int, reason: str | None,
        now: datetime,
    ) -> SkillPackage | None:
        del reason  # retained in enablement audit only; package facts remain immutable.
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT * FROM skill_packages WHERE skill_id=?", (skill_id,)
            ).fetchone()
            if row is None:
                return None
            if int(row["revision"]) != expected_revision:
                raise ValueError("stale_revision")
            if row["retired_at"] is None:
                connection.execute(
                    """UPDATE skill_packages SET retired_at=?, revision=revision+1
                    WHERE skill_id=? AND revision=?""",
                    (_dump_datetime(now), skill_id, expected_revision),
                )
                row = connection.execute(
                    "SELECT * FROM skill_packages WHERE skill_id=?", (skill_id,)
                ).fetchone()
            return _skill_package_from_row(row)

    async def skill_enablements(self, skill_id: str) -> tuple[dict[str, Any], ...]:
        return await self._read(self._skill_enablements_sync, skill_id)

    def _skill_enablements_sync(self, skill_id: str) -> tuple[dict[str, Any], ...]:
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT scope_kind, scope_key, enabled, revision, updated_at, reason
                FROM skill_enablements WHERE skill_id=? ORDER BY scope_kind, scope_key""",
                (skill_id,),
            ).fetchall()
        return tuple({
            "scope_kind": row["scope_kind"],
            "project_id": row["scope_key"] if row["scope_kind"] == "project" else None,
            "enabled": bool(row["enabled"]), "revision": int(row["revision"]),
            "updated_at": row["updated_at"], "reason": row["reason"],
        } for row in rows)

    async def list_effective_skills(self, project_id: str) -> tuple[dict[str, Any], ...]:
        return await self._read(self._list_effective_skills_sync, project_id)

    def _list_effective_skills_sync(self, project_id: str) -> tuple[dict[str, Any], ...]:
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT p.skill_id,
                CASE WHEN pr.skill_id IS NOT NULL THEN pr.enabled
                     WHEN g.skill_id IS NOT NULL THEN g.enabled ELSE 0 END AS effective_enabled,
                CASE WHEN pr.skill_id IS NOT NULL THEN pr.scope_kind
                     WHEN g.skill_id IS NOT NULL THEN g.scope_kind ELSE NULL END AS scope_kind,
                CASE WHEN pr.skill_id IS NOT NULL THEN pr.revision
                     WHEN g.skill_id IS NOT NULL THEN g.revision ELSE 0 END AS revision
                FROM skill_packages AS p
                LEFT JOIN skill_enablements AS g ON g.skill_id=p.skill_id
                  AND g.scope_kind='global' AND g.scope_key='__global__'
                LEFT JOIN skill_enablements AS pr ON pr.skill_id=p.skill_id
                  AND pr.scope_kind='project' AND pr.scope_key=?
                WHERE p.retired_at IS NULL ORDER BY p.display_name COLLATE NOCASE, p.skill_id""",
                (project_id,),
            ).fetchall()
        return tuple({
            "skill_id": row["skill_id"], "effective_enabled": bool(row["effective_enabled"]),
            "scope_kind": row["scope_kind"], "project_id": project_id,
            "revision": int(row["revision"]),
        } for row in rows)

    async def get_run_skill_snapshots(self, run_id: str) -> tuple[SkillSnapshot, ...]:
        return await self._read(self._get_run_skill_snapshots_sync, run_id)

    def _get_run_skill_snapshots_sync(self, run_id: str) -> tuple[SkillSnapshot, ...]:
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT * FROM run_skill_snapshots WHERE run_id=?
                ORDER BY catalog_position, skill_id""", (run_id,)
            ).fetchall()
        return tuple(_skill_snapshot_from_row(row) for row in rows)

    async def append_run_skill_load(self, load: SkillLoad) -> None:
        await self._write(self._append_run_skill_load_sync, load)

    def _append_run_skill_load_sync(self, load: SkillLoad) -> None:
        with self._transaction() as connection:
            connection.execute(
                """INSERT INTO run_skill_loads(
                load_id, run_id, skill_id, content_sha256, resource_kind,
                reference_path, source_call_id, loaded_at
                ) VALUES (?,?,?,?,?,?,?,?)""",
                (load.load_id, load.run_id, load.skill_id, load.content_sha256,
                 load.resource_kind, load.reference_path, load.source_call_id,
                 _dump_datetime(load.loaded_at)),
            )

    async def list_run_skill_loads(self, run_id: str) -> tuple[SkillLoad, ...]:
        return await self._read(self._list_run_skill_loads_sync, run_id)

    def _list_run_skill_loads_sync(self, run_id: str) -> tuple[SkillLoad, ...]:
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT * FROM run_skill_loads WHERE run_id=?
                ORDER BY loaded_at, load_id""", (run_id,)
            ).fetchall()
        return tuple(_skill_load_from_row(row) for row in rows)

    async def create_managed_host(self, record: ManagedHostRecord) -> None:
        await self._write(self._create_managed_host_sync, record)

    def _create_managed_host_sync(self, record: ManagedHostRecord) -> None:
        with self._transaction() as connection:
            connection.execute(
                """INSERT INTO managed_hosts(
                machine_id, display_name, address, port, username, working_directory,
                role, labels_json, credential_ref, credential_version,
                connect_timeout_seconds, command_timeout_seconds, status, revision,
                host_key_status, host_key_algorithm, host_key_fingerprint,
                reachability, last_checked_at, safe_error_code, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                _managed_host_values(record),
            )

    async def get_managed_host(self, machine_id: str) -> ManagedHostRecord | None:
        return await self._read(self._get_managed_host_sync, machine_id)

    def _get_managed_host_sync(self, machine_id: str) -> ManagedHostRecord | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM managed_hosts WHERE machine_id=?", (machine_id,)
            ).fetchone()
        return _managed_host_from_row(row) if row is not None else None

    async def list_managed_hosts(self) -> tuple[ManagedHostRecord, ...]:
        return await self._read(self._list_managed_hosts_sync)

    def _list_managed_hosts_sync(self) -> tuple[ManagedHostRecord, ...]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM managed_hosts ORDER BY display_name, machine_id"
            ).fetchall()
        return tuple(_managed_host_from_row(row) for row in rows)

    async def compare_and_set_managed_host(
        self, record: ManagedHostRecord, *, expected_revision: int
    ) -> bool:
        return await self._write(
            self._compare_and_set_managed_host_sync, record, expected_revision
        )

    def _compare_and_set_managed_host_sync(
        self, record: ManagedHostRecord, expected_revision: int
    ) -> bool:
        with self._transaction() as connection:
            result = connection.execute(
                """UPDATE managed_hosts SET
                display_name=?, address=?, port=?, username=?, working_directory=?, role=?,
                labels_json=?, credential_ref=?, credential_version=?,
                connect_timeout_seconds=?, command_timeout_seconds=?, status=?, revision=?,
                host_key_status=?, host_key_algorithm=?, host_key_fingerprint=?, reachability=?,
                last_checked_at=?, safe_error_code=?, updated_at=?
                WHERE machine_id=? AND revision=?""",
                _managed_host_update_values(record, expected_revision),
            )
        return result.rowcount == 1

    async def create_host_group(self, record: ManagedHostGroupRecord) -> None:
        await self._write(self._create_host_group_sync, record)

    def _create_host_group_sync(self, record: ManagedHostGroupRecord) -> None:
        with self._transaction() as connection:
            connection.execute(
                "INSERT INTO managed_host_groups(group_id, display_name, revision, updated_at) VALUES (?,?,?,?)",
                (record.group_id, record.display_name, record.revision, _dump_datetime(record.updated_at)),
            )
            connection.executemany(
                "INSERT INTO managed_host_group_members(group_id, machine_id, position) VALUES (?,?,?)",
                ((record.group_id, machine_id, index) for index, machine_id in enumerate(record.machine_ids)),
            )

    async def get_host_group(self, group_id: str) -> ManagedHostGroupRecord | None:
        return await self._read(self._get_host_group_sync, group_id)

    def _get_host_group_sync(self, group_id: str) -> ManagedHostGroupRecord | None:
        with self._connection() as connection:
            return _host_group_from_connection(connection, group_id)

    async def list_host_groups(self) -> tuple[ManagedHostGroupRecord, ...]:
        return await self._read(self._list_host_groups_sync)

    def _list_host_groups_sync(self) -> tuple[ManagedHostGroupRecord, ...]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT group_id FROM managed_host_groups ORDER BY display_name, group_id"
            ).fetchall()
            return tuple(
                item for row in rows
                if (item := _host_group_from_connection(connection, str(row["group_id"]))) is not None
            )

    async def compare_and_set_host_group(
        self, record: ManagedHostGroupRecord, *, expected_revision: int
    ) -> bool:
        return await self._write(
            self._compare_and_set_host_group_sync, record, expected_revision
        )

    def _compare_and_set_host_group_sync(
        self, record: ManagedHostGroupRecord, expected_revision: int
    ) -> bool:
        with self._transaction() as connection:
            result = connection.execute(
                """UPDATE managed_host_groups SET display_name=?, revision=?, updated_at=?
                WHERE group_id=? AND revision=?""",
                (record.display_name, record.revision, _dump_datetime(record.updated_at),
                 record.group_id, expected_revision),
            )
            if result.rowcount != 1:
                return False
            connection.execute(
                "DELETE FROM managed_host_group_members WHERE group_id=?", (record.group_id,)
            )
            connection.executemany(
                "INSERT INTO managed_host_group_members(group_id, machine_id, position) VALUES (?,?,?)",
                ((record.group_id, machine_id, index) for index, machine_id in enumerate(record.machine_ids)),
            )
        return True

    async def delete_host_group(self, group_id: str, *, expected_revision: int) -> bool:
        return await self._write(
            self._delete_host_group_sync, group_id, expected_revision
        )

    def _delete_host_group_sync(self, group_id: str, expected_revision: int) -> bool:
        with self._transaction() as connection:
            result = connection.execute(
                "DELETE FROM managed_host_groups WHERE group_id=? AND revision=?",
                (group_id, expected_revision),
            )
        return result.rowcount == 1

    async def list_project_server_scope(
        self, project_id: str
    ) -> ProjectServerScopeRecord | None:
        return await self._read(self._list_project_server_scope_sync, project_id)

    def _list_project_server_scope_sync(
        self, project_id: str
    ) -> ProjectServerScopeRecord | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM project_server_scopes WHERE project_id=?", (project_id,)
            ).fetchone()
        return _project_scope_from_row(row) if row is not None else None

    async def list_all_project_server_scopes(self) -> tuple[ProjectServerScopeRecord, ...]:
        return await self._read(self._list_all_project_server_scopes_sync)

    def _list_all_project_server_scopes_sync(self) -> tuple[ProjectServerScopeRecord, ...]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM project_server_scopes ORDER BY project_id"
            ).fetchall()
        return tuple(_project_scope_from_row(row) for row in rows)

    async def create_project_server_scope(self, record: ProjectServerScopeRecord) -> None:
        await self._write(self._create_project_server_scope_sync, record)

    def _create_project_server_scope_sync(self, record: ProjectServerScopeRecord) -> None:
        with self._transaction() as connection:
            connection.execute(
                """INSERT INTO project_server_scopes(
                project_id, revision, machine_ids_json, sources_json, updated_at
                ) VALUES (?,?,?,?,?)""",
                (record.project_id, record.revision, _dump_json(record.machine_ids),
                 _dump_json(record.sources), _dump_datetime(record.updated_at)),
            )

    async def compare_and_set_project_server_scope(
        self, record: ProjectServerScopeRecord, *, expected_revision: int
    ) -> bool:
        return await self._write(
            self._compare_and_set_project_server_scope_sync, record, expected_revision
        )

    def _compare_and_set_project_server_scope_sync(
        self, record: ProjectServerScopeRecord, expected_revision: int
    ) -> bool:
        with self._transaction() as connection:
            result = connection.execute(
                """UPDATE project_server_scopes
                SET revision=?, machine_ids_json=?, sources_json=?, updated_at=?
                WHERE project_id=? AND revision=?""",
                (record.revision, _dump_json(record.machine_ids), _dump_json(record.sources),
                 _dump_datetime(record.updated_at), record.project_id, expected_revision),
            )
        return result.rowcount == 1

    async def get_session_server_scope(
        self, session_id: str
    ) -> SessionServerScopeRecord | None:
        return await self._read(self._get_session_server_scope_sync, session_id)

    def _get_session_server_scope_sync(self, session_id: str) -> SessionServerScopeRecord | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM session_server_scopes WHERE session_id=?", (session_id,)
            ).fetchone()
        return _session_scope_from_row(row) if row is not None else None

    async def create_session_server_scope(self, record: SessionServerScopeRecord) -> None:
        await self._write(self._create_session_server_scope_sync, record)

    def _create_session_server_scope_sync(self, record: SessionServerScopeRecord) -> None:
        with self._transaction() as connection:
            connection.execute(
                """INSERT INTO session_server_scopes(
                session_id, revision, source_project_scope_revision, machine_ids_json, updated_at
                ) VALUES (?,?,?,?,?)""",
                (record.session_id, record.revision, record.source_project_scope_revision,
                 _dump_json(record.machine_ids), _dump_datetime(record.updated_at)),
            )

    async def compare_and_set_session_server_scope(
        self, record: SessionServerScopeRecord, *, expected_revision: int
    ) -> bool:
        return await self._write(
            self._compare_and_set_session_server_scope_sync, record, expected_revision
        )

    def _compare_and_set_session_server_scope_sync(
        self, record: SessionServerScopeRecord, expected_revision: int
    ) -> bool:
        with self._transaction() as connection:
            result = connection.execute(
                """UPDATE session_server_scopes
                SET revision=?, source_project_scope_revision=?, machine_ids_json=?, updated_at=?
                WHERE session_id=? AND revision=?""",
                (record.revision, record.source_project_scope_revision,
                 _dump_json(record.machine_ids), _dump_datetime(record.updated_at),
                 record.session_id, expected_revision),
            )
        return result.rowcount == 1

    async def append_host_health_event(
        self, machine_id: str, *, reachability: str, safe_error_code: str | None,
        observed_key: HostKeyFingerprint | None, checked_at: datetime,
    ) -> None:
        await self._write(
            self._append_host_health_event_sync, machine_id, reachability,
            safe_error_code, observed_key, checked_at,
        )

    def _append_host_health_event_sync(
        self, machine_id: str, reachability: str, safe_error_code: str | None,
        observed_key: HostKeyFingerprint | None, checked_at: datetime,
    ) -> None:
        with self._transaction() as connection:
            connection.execute(
                """INSERT INTO managed_host_health_events(
                event_id, machine_id, reachability, safe_error_code,
                observed_key_algorithm, observed_key_fingerprint, checked_at
                ) VALUES (?,?,?,?,?,?,?)""",
                (f"hhe-{uuid4().hex}", machine_id, reachability, safe_error_code,
                 observed_key.algorithm if observed_key else None,
                 observed_key.fingerprint if observed_key else None,
                 _dump_datetime(checked_at)),
            )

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


def _working_summary_from_row(row: sqlite3.Row) -> SessionWorkingSummary:
    return SessionWorkingSummary(
        session_id=str(row["session_id"]), content=str(row["content"]),
        last_summarized_message_id=row["last_summarized_message_id"],
        tokens_at_last_success=int(row["tokens_at_last_success"]),
        tool_call_cursor=row["tool_call_cursor"], revision=int(row["revision"]),
    )


def _context_compaction_from_row(row: sqlite3.Row) -> ContextCompactionRecord:
    return ContextCompactionRecord(
        compaction_id=str(row["compaction_id"]), session_id=str(row["session_id"]),
        run_id=str(row["run_id"]) if row["run_id"] is not None else None,
        message_id=str(row["message_id"]), strategy=str(row["strategy"]),
        trigger=str(row["trigger"]),
        coverage_start_message_id=str(row["coverage_start_message_id"]),
        coverage_end_message_id=str(row["coverage_end_message_id"]),
        tail_start_message_id=str(row["tail_start_message_id"]),
        before_tokens=int(row["before_tokens"]), after_tokens=int(row["after_tokens"]),
        recovery_material=tuple(json.loads(str(row["recovery_material_json"]))),
        failure_reason=(str(row["failure_reason"])
                        if row["failure_reason"] is not None else None),
        created_at=_load_datetime(str(row["created_at"])),
        prompt_id=str(row["prompt_id"]),
        prompt_runtime_version=str(row["prompt_runtime_version"]),
        prompt_runtime_sha256=str(row["prompt_runtime_sha256"]),
    )


def _interaction_source_run_id(payload: str) -> str | None:
    try:
        value = json.loads(payload)
    except (TypeError, json.JSONDecodeError):
        return None
    return str(value.get("source_run_id")) if isinstance(value, dict) and value.get("source_run_id") else None


def _dump_optional_datetime(value: datetime | None) -> str | None:
    return None if value is None else _dump_datetime(value)


def _load_datetime(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(timezone.utc)


def _load_optional_datetime(value: str | None) -> datetime | None:
    return None if value is None else _load_datetime(value)


def _attachment_from_row(row: sqlite3.Row) -> AttachmentRecord:
    return AttachmentRecord(
        attachment_id=str(row["attachment_id"]),
        actor_id=str(row["actor_id"]),
        draft_id=str(row["draft_id"]) if row["draft_id"] is not None else None,
        session_id=str(row["session_id"]) if row["session_id"] is not None else None,
        state=AttachmentState(str(row["state"])),
        display_name=str(row["display_name"]),
        declared_media_type=(
            str(row["declared_media_type"])
            if row["declared_media_type"] is not None else None
        ),
        sniffed_media_type=str(row["sniffed_media_type"]),
        byte_count=int(row["byte_count"]),
        blob_sha256=str(row["blob_sha256"]),
        storage_key=str(row["storage_key"]),
        created_at=_load_datetime(str(row["created_at"])),
        expires_at=_load_optional_datetime(row["expires_at"]),
        claimed_at=_load_optional_datetime(row["claimed_at"]),
        source=str(row["source"]),
        idempotency_key=(
            str(row["idempotency_key"])
            if row["idempotency_key"] is not None else None
        ),
    )


def _skill_import_values(record: SkillImport) -> tuple[Any, ...]:
    return (
        record.import_id, record.archive_sha256, record.state,
        _dump_optional_json(record.preview), _dump_json(record.warning_codes),
        record.error_code, _dump_datetime(record.created_at),
        _dump_datetime(record.expires_at), _dump_optional_datetime(record.confirmed_at),
        record.skill_id,
    )


def _skill_import_from_row(row: sqlite3.Row) -> SkillImport:
    return SkillImport(
        import_id=row["import_id"], archive_sha256=row["archive_sha256"],
        state=row["state"],
        preview=json.loads(row["preview_json"]) if row["preview_json"] else None,
        warning_codes=tuple(json.loads(row["warning_codes_json"])),
        error_code=row["error_code"], created_at=_load_datetime(row["created_at"]),
        expires_at=_load_datetime(row["expires_at"]),
        confirmed_at=_load_optional_datetime(row["confirmed_at"]), skill_id=row["skill_id"],
    )


def _skill_package_values(record: SkillPackage) -> tuple[Any, ...]:
    return (
        record.skill_id, record.content_sha256, record.archive_sha256,
        record.display_name, record.description, record.version,
        _dump_json(record.manifest), _dump_json(record.metadata_warning_codes),
        _dump_json(record.files), record.revision, _dump_datetime(record.installed_at),
        _dump_optional_datetime(record.retired_at),
    )


def _skill_package_from_row(row: sqlite3.Row) -> SkillPackage:
    return SkillPackage(
        skill_id=row["skill_id"], content_sha256=row["content_sha256"],
        archive_sha256=row["archive_sha256"], display_name=row["display_name"],
        description=row["description"], version=row["version"],
        manifest=json.loads(row["manifest_json"]),
        metadata_warning_codes=tuple(json.loads(row["metadata_warning_codes_json"])),
        files=tuple(json.loads(row["files_json"])), revision=int(row["revision"]),
        installed_at=_load_datetime(row["installed_at"]),
        retired_at=_load_optional_datetime(row["retired_at"]),
    )


def _skill_snapshot_from_row(row: sqlite3.Row) -> SkillSnapshot:
    return SkillSnapshot(
        skill_id=row["skill_id"], content_sha256=row["content_sha256"],
        display_name=row["display_name"], version=row["version"],
        description=row["description"], scope_kind=row["scope_kind"],
        project_id=row["project_id"],
        selected_by_user=bool(row["selected_by_user"]),
        catalog_position=int(row["catalog_position"]),
    )


def _skill_load_from_row(row: sqlite3.Row) -> SkillLoad:
    return SkillLoad(
        load_id=row["load_id"], run_id=row["run_id"], skill_id=row["skill_id"],
        content_sha256=row["content_sha256"], resource_kind=row["resource_kind"],
        reference_path=row["reference_path"], source_call_id=row["source_call_id"],
        loaded_at=_load_datetime(row["loaded_at"]),
    )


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
        record.project_id,
        _dump_json(record.disabled_plugin_ids),
        record.compaction_failure_count,
        int(record.auto_compaction_circuit_open),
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
        project_id=row["project_id"] if "project_id" in row.keys() else None,
        disabled_plugin_ids=(
            tuple(json.loads(row["disabled_plugin_ids_json"]))
            if "disabled_plugin_ids_json" in row.keys() else ()
        ),
        compaction_failure_count=(
            int(row["compaction_failure_count"])
            if "compaction_failure_count" in row.keys() else 0
        ),
        auto_compaction_circuit_open=(
            bool(row["auto_compaction_circuit_open"])
            if "auto_compaction_circuit_open" in row.keys() else False
        ),
    )


def _project_from_row(row: sqlite3.Row) -> ProjectRecord:
    return ProjectRecord(
        project_id=row["project_id"], actor_id=row["actor_id"],
        display_name=row["display_name"], workspace_root=row["workspace_root"],
        status=ProjectStatus(row["status"]), revision=int(row["revision"]),
        created_at=_load_datetime(row["created_at"]),
        updated_at=_load_datetime(row["updated_at"]),
    )


def _managed_host_values(record: ManagedHostRecord) -> tuple[Any, ...]:
    return (
        record.machine_id, record.display_name, record.address, record.port,
        record.username, record.working_directory, record.role, _dump_json(record.labels),
        record.credential_ref.ref, record.credential_ref.version,
        record.connect_timeout_seconds, record.command_timeout_seconds,
        record.status.value, record.revision, record.host_key_status.value,
        record.host_key.algorithm if record.host_key else None,
        record.host_key.fingerprint if record.host_key else None,
        record.reachability.value, _dump_optional_datetime(record.last_checked_at),
        record.safe_error_code, _dump_datetime(record.created_at), _dump_datetime(record.updated_at),
    )


def _managed_host_update_values(
    record: ManagedHostRecord, expected_revision: int
) -> tuple[Any, ...]:
    values = _managed_host_values(record)
    return (*values[1:-2], values[-1], record.machine_id, expected_revision)


def _managed_host_from_row(row: sqlite3.Row) -> ManagedHostRecord:
    algorithm = row["host_key_algorithm"]
    fingerprint = row["host_key_fingerprint"]
    host_key = (
        HostKeyFingerprint(algorithm=str(algorithm), fingerprint=str(fingerprint))
        if algorithm is not None and fingerprint is not None
        else None
    )
    return ManagedHostRecord(
        machine_id=str(row["machine_id"]), display_name=str(row["display_name"]),
        address=str(row["address"]), port=int(row["port"]), username=str(row["username"]),
        working_directory=str(row["working_directory"]), role=row["role"],
        labels=tuple(json.loads(row["labels_json"])),
        credential_ref=CredentialRef(
            ref=str(row["credential_ref"]), version=int(row["credential_version"]),
        ),
        connect_timeout_seconds=float(row["connect_timeout_seconds"]),
        command_timeout_seconds=float(row["command_timeout_seconds"]),
        status=ManagedHostStatus(str(row["status"])), revision=int(row["revision"]),
        host_key_status=HostKeyStatus(str(row["host_key_status"])), host_key=host_key,
        reachability=HostReachability(str(row["reachability"])),
        last_checked_at=_load_optional_datetime(row["last_checked_at"]),
        safe_error_code=row["safe_error_code"], created_at=_load_datetime(row["created_at"]),
        updated_at=_load_datetime(row["updated_at"]),
    )


def _host_group_from_connection(
    connection: sqlite3.Connection, group_id: str
) -> ManagedHostGroupRecord | None:
    row = connection.execute(
        "SELECT * FROM managed_host_groups WHERE group_id=?", (group_id,)
    ).fetchone()
    if row is None:
        return None
    members = connection.execute(
        """SELECT machine_id FROM managed_host_group_members
        WHERE group_id=? ORDER BY position, machine_id""", (group_id,)
    ).fetchall()
    return ManagedHostGroupRecord(
        group_id=str(row["group_id"]), display_name=str(row["display_name"]),
        machine_ids=tuple(str(item["machine_id"]) for item in members),
        revision=int(row["revision"]), updated_at=_load_datetime(row["updated_at"]),
    )


def _project_scope_from_row(row: sqlite3.Row) -> ProjectServerScopeRecord:
    return ProjectServerScopeRecord(
        project_id=str(row["project_id"]), revision=int(row["revision"]),
        machine_ids=tuple(json.loads(row["machine_ids_json"])),
        sources=tuple(tuple(item) for item in json.loads(row["sources_json"])),
        updated_at=_load_datetime(row["updated_at"]),
    )


def _session_scope_from_row(row: sqlite3.Row) -> SessionServerScopeRecord:
    return SessionServerScopeRecord(
        session_id=str(row["session_id"]), revision=int(row["revision"]),
        source_project_scope_revision=int(row["source_project_scope_revision"]),
        machine_ids=tuple(json.loads(row["machine_ids_json"])),
        updated_at=_load_datetime(row["updated_at"]),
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
        record.llm_calls, record.tool_calls, int(record.usage_reported),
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
        usage_reported=bool(row["usage_reported"]),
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
        record.root_user_message_id, record.source_call_id, record.tool_name, _dump_json(record.arguments),
        record.arguments_digest, record.status.value, record.effect_kind,
        record.dispatch_phase.value, record.dispatch_token,
        record.operation_run_id, record.operation_call_id,
        record.prepared_action_id, record.prepared_action_hash, record.interaction_id,
        record.approval_id, record.authorization_id, record.grant_id, record.receipt_id,
        _dump_json(record.verification_fact_ids),
        _dump_optional_json(record.result), _dump_optional_json(record.error),
        _dump_json(record.artifact_ids), _dump_datetime(record.created_at),
        _dump_optional_datetime(record.started_at), _dump_optional_datetime(record.completed_at),
        record.record_revision,
    )


def _tool_call_from_row(row: sqlite3.Row) -> ToolCallRecord:
    return ToolCallRecord(
        part_id=row["part_id"], session_id=row["session_id"], source_run_id=row["source_run_id"],
        source_message_id=row["source_message_id"], root_user_message_id=row["root_user_message_id"],
        source_call_id=row["source_call_id"],
        tool_name=row["tool_name"], arguments=json.loads(row["arguments_json"]),
        arguments_digest=row["arguments_digest"], status=ToolCallStatus(row["status"]),
        effect_kind=row["effect_kind"], dispatch_phase=DispatchPhase(row["dispatch_phase"]),
        dispatch_token=row["dispatch_token"],
        operation_run_id=row["operation_run_id"], operation_call_id=row["operation_call_id"],
        prepared_action_id=row["prepared_action_id"], prepared_action_hash=row["prepared_action_hash"],
        interaction_id=row["interaction_id"],
        approval_id=row["approval_id"], authorization_id=row["authorization_id"],
        grant_id=row["grant_id"], receipt_id=row["receipt_id"],
        verification_fact_ids=tuple(json.loads(row["verification_fact_ids_json"])),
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
