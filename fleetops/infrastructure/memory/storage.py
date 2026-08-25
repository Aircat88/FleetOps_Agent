"""Managed application-data storage for Memory facts.

The store owns one SQLite database.  It deliberately exposes only repository
operations; plugins and Tools never receive a connection or a filesystem path.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import sqlite3


_SCHEMA_VERSION = 7


class MemoryStorage:
    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()
        self.path = self.root / "memory.sqlite"
        self._repository = None
        self._review_journal = None
        self._activity_journal = None

    @property
    def repository(self):
        if self._repository is None:
            from fleetops.infrastructure.memory.repository import SQLiteMemoryRepository
            self._repository = SQLiteMemoryRepository(self)
        return self._repository

    @property
    def review_journal(self):
        if self._review_journal is None:
            from fleetops.infrastructure.memory.review_journal import SQLiteReviewJobJournal
            self._review_journal = SQLiteReviewJobJournal(self)
        return self._review_journal

    @property
    def activity_journal(self):
        if self._activity_journal is None:
            from fleetops.infrastructure.memory.activity_journal import SQLiteMemoryActivityJournal
            self._activity_journal = SQLiteMemoryActivityJournal(self)
        return self._activity_journal

    async def initialize(self) -> None:
        await asyncio.to_thread(self._initialize_sync)

    def connect(self) -> sqlite3.Connection:
        self.root.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=10.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=5000")
        connection.execute("PRAGMA journal_mode=WAL")
        return connection

    def _initialize_sync(self) -> None:
        # `connect()` creates the SQLite file, so capture this before opening it.
        # Only an existing store needs a recoverable pre-migration snapshot.
        existing_store = self.path.exists()
        conn = self.connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS memory_schema (
                    version INTEGER NOT NULL
                );
                INSERT INTO memory_schema(version)
                    SELECT 1 WHERE NOT EXISTS (SELECT 1 FROM memory_schema);
                CREATE TABLE IF NOT EXISTS memory_candidates (
                    candidate_id TEXT PRIMARY KEY,
                    actor_id TEXT NOT NULL,
                    project_id TEXT,
                    scope TEXT NOT NULL CHECK(scope IN ('project','actor_private')),
                    kind TEXT NOT NULL,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    applicable_conditions TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('pending','confirmed','rejected','expired')),
                    revision INTEGER NOT NULL CHECK(revision >= 1),
                    content_hash TEXT NOT NULL,
                    proposed_by TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    CHECK((scope='project' AND project_id IS NOT NULL)
                       OR (scope='actor_private' AND project_id IS NULL))
                );
                CREATE INDEX IF NOT EXISTS idx_memory_candidates_scope
                    ON memory_candidates(actor_id, project_id, scope, status);
                CREATE TABLE IF NOT EXISTS memory_candidate_sources (
                    candidate_id TEXT NOT NULL REFERENCES memory_candidates(candidate_id) ON DELETE CASCADE,
                    ordinal INTEGER NOT NULL,
                    source_kind TEXT NOT NULL,
                    citation TEXT NOT NULL,
                    content_hash TEXT,
                    version TEXT,
                    available INTEGER NOT NULL CHECK(available IN (0,1)),
                    PRIMARY KEY(candidate_id, ordinal)
                );
                CREATE TABLE IF NOT EXISTS memory_records (
                    memory_id TEXT PRIMARY KEY,
                    actor_id TEXT NOT NULL,
                    project_id TEXT,
                    scope TEXT NOT NULL CHECK(scope IN ('project','actor_private')),
                    kind TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('active','contradicted','superseded','retired')),
                    active_revision INTEGER NOT NULL CHECK(active_revision >= 1),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_used_at TEXT,
                    CHECK((scope='project' AND project_id IS NOT NULL)
                       OR (scope='actor_private' AND project_id IS NULL))
                );
                CREATE INDEX IF NOT EXISTS idx_memory_records_scope
                    ON memory_records(actor_id, project_id, scope, status);
                CREATE TABLE IF NOT EXISTS memory_revisions (
                    revision_id TEXT PRIMARY KEY,
                    memory_id TEXT NOT NULL REFERENCES memory_records(memory_id) ON DELETE CASCADE,
                    revision INTEGER NOT NULL,
                    actor_id TEXT NOT NULL,
                    project_id TEXT,
                    scope TEXT NOT NULL CHECK(scope IN ('project','actor_private')),
                    kind TEXT NOT NULL,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    applicable_conditions TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    confirmed_by TEXT NOT NULL,
                    confirmed_at TEXT NOT NULL,
                    UNIQUE(memory_id, revision)
                );
                CREATE TABLE IF NOT EXISTS memory_revision_sources (
                    revision_id TEXT NOT NULL REFERENCES memory_revisions(revision_id) ON DELETE CASCADE,
                    ordinal INTEGER NOT NULL,
                    source_kind TEXT NOT NULL,
                    citation TEXT NOT NULL,
                    content_hash TEXT,
                    version TEXT,
                    available INTEGER NOT NULL CHECK(available IN (0,1)),
                    PRIMARY KEY(revision_id, ordinal)
                );
                CREATE TABLE IF NOT EXISTS memory_relations (
                    memory_id TEXT NOT NULL REFERENCES memory_records(memory_id) ON DELETE CASCADE,
                    related_memory_id TEXT NOT NULL,
                    relation TEXT NOT NULL,
                    PRIMARY KEY(memory_id, related_memory_id, relation)
                );
                CREATE TABLE IF NOT EXISTS memory_tombstones (
                    memory_id TEXT PRIMARY KEY,
                    purged_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS memory_index_outbox (
                    event_id TEXT PRIMARY KEY,
                    memory_id TEXT NOT NULL,
                    revision_id TEXT,
                    operation TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    delivered_at TEXT
                );
                CREATE TABLE IF NOT EXISTS memory_review_jobs (
                    job_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    environment_id TEXT NOT NULL,
                    workspace_root TEXT NOT NULL,
                    scope_revision INTEGER NOT NULL,
                    trigger TEXT NOT NULL,
                    window_end TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('pending','running','retry','completed','failed','cancelled')),
                    attempts INTEGER NOT NULL CHECK(attempts >= 0),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    started_at TEXT,
                    completed_at TEXT,
                    prompt_id TEXT NOT NULL DEFAULT '',
                    prompt_runtime_version TEXT NOT NULL DEFAULT '',
                    prompt_runtime_sha256 TEXT NOT NULL DEFAULT '',
                    review_model_id TEXT NOT NULL DEFAULT '',
                    review_input_tokens INTEGER NOT NULL DEFAULT 0,
                    review_output_tokens INTEGER NOT NULL DEFAULT 0,
                    review_timeout_seconds REAL NOT NULL DEFAULT 0,
                    input_tokens INTEGER NOT NULL DEFAULT 0,
                    output_tokens INTEGER NOT NULL DEFAULT 0,
                    duration_ms INTEGER,
                    empty_reason TEXT,
                    source_cursor TEXT,
                    next_cursor TEXT,
                    result_count INTEGER NOT NULL DEFAULT 0 CHECK(result_count >= 0),
                    last_error_code TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_memory_review_jobs_ready
                    ON memory_review_jobs(status, created_at);
                CREATE TABLE IF NOT EXISTS memory_review_state (
                    session_id TEXT PRIMARY KEY,
                    review_turn_count INTEGER NOT NULL CHECK(review_turn_count >= 0)
                );
                CREATE TABLE IF NOT EXISTS memory_activity (
                    activity_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    title TEXT NOT NULL,
                    status TEXT NOT NULL,
                    memory_id TEXT,
                    candidate_id TEXT,
                    created_at TEXT NOT NULL,
                    CHECK(memory_id IS NOT NULL OR candidate_id IS NOT NULL)
                );
                CREATE INDEX IF NOT EXISTS idx_memory_activity_session
                    ON memory_activity(session_id, created_at, activity_id);
                CREATE TABLE IF NOT EXISTS memory_project_settings (
                    actor_id TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
                    revision INTEGER NOT NULL CHECK(revision >= 1),
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(actor_id, project_id)
                );
                """
            )
            version_row = conn.execute("SELECT version FROM memory_schema LIMIT 1").fetchone()
            version = int(version_row["version"])
            if version > _SCHEMA_VERSION:
                raise RuntimeError("memory schema version is newer than this FleetOps build")
            if version < _SCHEMA_VERSION and existing_store:
                self._backup_before_migration(conn, version)
            if version < 2:
                self._migrate_v2(conn)
                version = 2
            if version < 3:
                self._migrate_v3(conn)
                version = 3
            if version < 4:
                self._migrate_v4(conn)
                version = 4
            if version < 5:
                self._migrate_v5(conn)
                version = 5
            if version < 6:
                self._migrate_v6(conn)
                version = 6
            if version < 7:
                self._migrate_v7(conn)
                version = 7
            conn.execute("UPDATE memory_schema SET version=?", (version,))
            review_columns = {
                str(row["name"])
                for row in conn.execute("PRAGMA table_info(memory_review_jobs)")
            }
            for column in (
                "prompt_id", "prompt_runtime_version", "prompt_runtime_sha256",
                "review_model_id", "review_input_tokens", "review_output_tokens",
                "review_timeout_seconds",
            ):
                if column not in review_columns:
                    conn.execute(
                        f"ALTER TABLE memory_review_jobs ADD COLUMN {column} TEXT NOT NULL DEFAULT ''"
                    )
            for column, definition in (
                ("source_cursor", "TEXT"),
                ("next_cursor", "TEXT"),
                ("result_count", "INTEGER NOT NULL DEFAULT 0"),
                ("last_error_code", "TEXT"),
            ):
                if column not in review_columns:
                    conn.execute(
                        f"ALTER TABLE memory_review_jobs ADD COLUMN {column} {definition}"
                    )
            conn.commit()
        finally:
            conn.close()

    def _backup_before_migration(self, conn: sqlite3.Connection, version: int) -> None:
        backup = self.root / f"memory.pre-v{version}.sqlite"
        if backup.exists():
            return
        destination = sqlite3.connect(backup)
        try:
            conn.backup(destination)
        finally:
            destination.close()

    @staticmethod
    def _migrate_v2(conn: sqlite3.Connection) -> None:
        """Add durable outbox, restore guard, and request-idempotency state."""

        outbox_columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(memory_index_outbox)")}
        for column, definition in (
            ("attempts", "INTEGER NOT NULL DEFAULT 0"),
            ("lease_owner", "TEXT"),
            ("lease_expires_at", "TEXT"),
            ("last_error", "TEXT"),
        ):
            if column not in outbox_columns:
                conn.execute(f"ALTER TABLE memory_index_outbox ADD COLUMN {column} {definition}")
        tombstone_columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(memory_tombstones)")}
        for column, definition in (
            ("actor_id", "TEXT"), ("project_id", "TEXT"), ("content_hash", "TEXT"),
        ):
            if column not in tombstone_columns:
                conn.execute(f"ALTER TABLE memory_tombstones ADD COLUMN {column} {definition}")
        conn.executescript(
            """
            CREATE INDEX IF NOT EXISTS idx_memory_index_outbox_ready
                ON memory_index_outbox(delivered_at, lease_expires_at, created_at);
            CREATE TABLE IF NOT EXISTS memory_idempotency (
                actor_id TEXT NOT NULL,
                project_id TEXT NOT NULL,
                operation TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                response_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY(actor_id, project_id, operation, idempotency_key)
            );
            """
        )

    @staticmethod
    def _migrate_v3(conn: sqlite3.Connection) -> None:
        review_columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(memory_review_jobs)")}
        for column, definition in (("lease_owner", "TEXT"), ("lease_expires_at", "TEXT")):
            if column not in review_columns:
                conn.execute(f"ALTER TABLE memory_review_jobs ADD COLUMN {column} {definition}")
        conn.executescript(
            """
            CREATE INDEX IF NOT EXISTS idx_memory_review_jobs_lease
                ON memory_review_jobs(status, lease_expires_at, created_at);
            CREATE TABLE IF NOT EXISTS memory_review_daily_usage (
                actor_id TEXT NOT NULL,
                project_id TEXT NOT NULL,
                day TEXT NOT NULL,
                tokens INTEGER NOT NULL CHECK(tokens >= 0),
                PRIMARY KEY(actor_id, project_id, day)
            );
            """
        )

    @staticmethod
    def _migrate_v4(conn: sqlite3.Connection) -> None:
        review_columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(memory_review_jobs)")}
        for column, definition in (
            ("review_model_id", "TEXT NOT NULL DEFAULT ''"),
            ("review_input_tokens", "INTEGER NOT NULL DEFAULT 0"),
            ("review_output_tokens", "INTEGER NOT NULL DEFAULT 0"),
            ("review_timeout_seconds", "REAL NOT NULL DEFAULT 0"),
        ):
            if column not in review_columns:
                conn.execute(f"ALTER TABLE memory_review_jobs ADD COLUMN {column} {definition}")

    @staticmethod
    def _migrate_v5(conn: sqlite3.Connection) -> None:
        """The derived index moved to the shared RetrievalIndexPort store."""

        conn.execute("DROP TABLE IF EXISTS memory_fts")

    @staticmethod
    def _migrate_v6(conn: sqlite3.Connection) -> None:
        """Persist actual bounded-worker usage and terminal audit facts."""

        review_columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(memory_review_jobs)")}
        for column, definition in (
            ("started_at", "TEXT"), ("completed_at", "TEXT"),
            ("input_tokens", "INTEGER NOT NULL DEFAULT 0"),
            ("output_tokens", "INTEGER NOT NULL DEFAULT 0"),
            ("duration_ms", "INTEGER"), ("empty_reason", "TEXT"),
        ):
            if column not in review_columns:
                conn.execute(f"ALTER TABLE memory_review_jobs ADD COLUMN {column} {definition}")

    @staticmethod
    def _migrate_v7(conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS memory_activity (
                activity_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                actor_id TEXT NOT NULL,
                project_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                title TEXT NOT NULL,
                status TEXT NOT NULL,
                memory_id TEXT,
                candidate_id TEXT,
                created_at TEXT NOT NULL,
                CHECK(memory_id IS NOT NULL OR candidate_id IS NOT NULL)
            );
            CREATE INDEX IF NOT EXISTS idx_memory_activity_session
                ON memory_activity(session_id, created_at, activity_id);
            """
        )

    async def close(self) -> None:
        # Connections are per operation, so close is intentionally idempotent.
        return None
