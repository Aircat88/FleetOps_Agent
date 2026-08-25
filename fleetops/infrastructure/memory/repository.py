"""SQLite Memory fact repository with scope-first authorization."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from uuid import uuid4

from fleetops.application.ports.memory import (
    CandidateUpdate, MemoryCandidateInput, MemoryCandidateResolvedError,
    MemoryNotFoundError, MemoryRepositoryError, MemoryRevisionConflictError,
    MemoryProjectSettings, MemoryRevisionInput, MemoryScopeDeniedError,
    MemorySourceDeniedError,
)
from fleetops.domain.memory import (
    MemoryActivityKind,
    MemoryCandidate,
    MemoryCandidateStatus,
    MemoryKind,
    MemoryRecord,
    MemoryRecordStatus,
    MemoryRelationKind,
    MemoryRevision,
    MemoryScope,
    MemorySearchResult,
    MemorySourceRef,
    content_digest,
    source_from_json,
)
from fleetops.domain.project import ProjectAccessContext
from fleetops.application.ports.retrieval import RetrievalEntry
from fleetops.infrastructure.memory.storage import MemoryStorage


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _queue_index(conn: sqlite3.Connection, memory_id: str, revision_id: str | None, operation: str) -> None:
    conn.execute(
        "INSERT INTO memory_index_outbox(event_id,memory_id,revision_id,operation,created_at) VALUES (?,?,?,?,?)",
        (f"idx-{uuid4().hex}", memory_id, revision_id, operation, _now()),
    )


def _record_activity(
    conn: sqlite3.Connection, access: ProjectAccessContext, *, kind: MemoryActivityKind,
    title: str, status: str, memory_id: str | None = None,
    candidate_id: str | None = None, created_at: str | None = None,
) -> None:
    conn.execute(
        """INSERT INTO memory_activity(
        activity_id,session_id,actor_id,project_id,kind,title,status,memory_id,candidate_id,created_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (
            f"mact-{uuid4().hex}", access.session_id, access.actor_id, access.project_id,
            kind.value, title[:256], status[:64], memory_id, candidate_id,
            created_at or _now(),
        ),
    )


@dataclass(frozen=True, slots=True)
class MemoryIndexOutboxEvent:
    event_id: str
    memory_id: str
    revision_id: str | None
    operation: str
    attempts: int


def _sources(conn: sqlite3.Connection, table: str, key: str, value: str) -> tuple[MemorySourceRef, ...]:
    rows = conn.execute(
        f"SELECT source_kind,citation,content_hash,version,available FROM {table} WHERE {key}=? ORDER BY ordinal",
        (value,),
    ).fetchall()
    return tuple(MemorySourceRef(
        source_kind=str(row["source_kind"]), citation=str(row["citation"]),
        content_hash=row["content_hash"], version=row["version"], available=bool(row["available"]),
    ) for row in rows)


def _insert_sources(conn: sqlite3.Connection, table: str, key: str, value: str, sources: tuple[MemorySourceRef, ...]) -> None:
    conn.executemany(
        f"INSERT INTO {table}({key},ordinal,source_kind,citation,content_hash,version,available) VALUES (?,?,?,?,?,?,?)",
        ((value, index, item.source_kind, item.citation, item.content_hash, item.version, int(item.available))
         for index, item in enumerate(sources)),
    )


class SQLiteMemoryRepository:
    def __init__(self, storage: MemoryStorage) -> None:
        self._storage = storage

    async def get_project_settings(
        self, access: ProjectAccessContext
    ) -> MemoryProjectSettings:
        return await asyncio.to_thread(self._get_project_settings, access)

    def _get_project_settings(
        self, access: ProjectAccessContext
    ) -> MemoryProjectSettings:
        conn = self._storage.connect()
        try:
            row = conn.execute(
                "SELECT enabled,revision FROM memory_project_settings WHERE actor_id=? AND project_id=?",
                (access.actor_id, access.project_id),
            ).fetchone()
            if row is None:
                return MemoryProjectSettings(enabled=True, revision=0)
            return MemoryProjectSettings(
                enabled=bool(row["enabled"]), revision=int(row["revision"])
            )
        finally:
            conn.close()

    async def set_project_enabled(
        self, access: ProjectAccessContext, *, enabled: bool, expected_revision: int
    ) -> MemoryProjectSettings:
        return await asyncio.to_thread(
            self._set_project_enabled, access, enabled, expected_revision
        )

    def _set_project_enabled(
        self, access: ProjectAccessContext, enabled: bool, expected_revision: int
    ) -> MemoryProjectSettings:
        conn = self._storage.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT enabled,revision FROM memory_project_settings WHERE actor_id=? AND project_id=?",
                (access.actor_id, access.project_id),
            ).fetchone()
            revision = int(row["revision"]) if row is not None else 0
            if revision != expected_revision:
                raise MemoryRevisionConflictError("memory project settings changed")
            next_revision = revision + 1
            conn.execute(
                "INSERT INTO memory_project_settings(actor_id,project_id,enabled,revision,updated_at) VALUES (?,?,?,?,?) "
                "ON CONFLICT(actor_id,project_id) DO UPDATE SET enabled=excluded.enabled,revision=excluded.revision,updated_at=excluded.updated_at",
                (access.actor_id, access.project_id, int(enabled), next_revision, _now()),
            )
            conn.commit()
            return MemoryProjectSettings(enabled=enabled, revision=next_revision)
        except MemoryRepositoryError:
            conn.rollback()
            raise
        except sqlite3.Error as exc:
            conn.rollback()
            raise MemoryRepositoryError("memory project settings could not be stored") from exc
        finally:
            conn.close()

    async def create_candidate(self, access: ProjectAccessContext, value: MemoryCandidateInput, *, proposed_by: str) -> MemoryCandidate:
        return await asyncio.to_thread(self._create_candidate, access, value, proposed_by)

    def _create_candidate(self, access: ProjectAccessContext, value: MemoryCandidateInput, proposed_by: str) -> MemoryCandidate:
        scope = value.suggested_scope
        project_id = access.project_id if scope is MemoryScope.PROJECT else None
        digest = content_digest(title=value.title, content=value.content, conditions=value.applicable_conditions, kind=value.kind)
        now = _now()
        candidate_id = f"cand-{uuid4().hex}"
        conn = self._storage.connect()
        try:
            existing = conn.execute(
                "SELECT candidate_id FROM memory_candidates WHERE actor_id=? AND scope=? AND "
                "((scope='project' AND project_id=?) OR scope='actor_private') AND status='pending' AND content_hash=?",
                (access.actor_id, scope.value, project_id, digest),
            ).fetchone()
            if existing is not None:
                return self._candidate(conn, str(existing["candidate_id"]))
            conn.execute(
                "INSERT INTO memory_candidates(candidate_id,actor_id,project_id,scope,kind,title,content,applicable_conditions,status,revision,content_hash,proposed_by,reason,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (candidate_id, access.actor_id, project_id, scope.value, value.kind.value, value.title, value.content,
                 value.applicable_conditions, MemoryCandidateStatus.PENDING.value, 1, digest, proposed_by, value.reason, now, now),
            )
            _insert_sources(conn, "memory_candidate_sources", "candidate_id", candidate_id, value.sources)
            _record_activity(
                conn, access, kind=MemoryActivityKind.CANDIDATE_PROPOSED,
                title=value.title, status=MemoryCandidateStatus.PENDING.value,
                candidate_id=candidate_id, created_at=now,
            )
            conn.commit()
            return self._candidate(conn, candidate_id)
        except sqlite3.Error as exc:
            conn.rollback()
            raise MemoryRepositoryError("candidate could not be stored") from exc
        finally:
            conn.close()

    async def get_candidate(self, access: ProjectAccessContext, candidate_id: str) -> MemoryCandidate | None:
        return await asyncio.to_thread(self._get_candidate, access, candidate_id)

    def _get_candidate(self, access: ProjectAccessContext, candidate_id: str) -> MemoryCandidate | None:
        conn = self._storage.connect()
        try:
            row = conn.execute(
                "SELECT * FROM memory_candidates WHERE candidate_id=? AND actor_id=? AND "
                "(scope='actor_private' OR project_id=?)",
                (candidate_id, access.actor_id, access.project_id),
            ).fetchone()
            return self._candidate(conn, candidate_id) if row else None
        finally:
            conn.close()

    async def list_candidates(self, access: ProjectAccessContext, statuses: tuple[MemoryCandidateStatus, ...] = ()) -> tuple[MemoryCandidate, ...]:
        return await asyncio.to_thread(self._list_candidates, access, statuses)

    def _list_candidates(self, access: ProjectAccessContext, statuses: tuple[MemoryCandidateStatus, ...]) -> tuple[MemoryCandidate, ...]:
        conn = self._storage.connect()
        try:
            params: list[object] = [access.actor_id, access.project_id]
            clause = ""
            if statuses:
                clause = " AND status IN (" + ",".join("?" for _ in statuses) + ")"
                params.extend(item.value for item in statuses)
            rows = conn.execute(
                "SELECT candidate_id FROM memory_candidates WHERE actor_id=? AND "
                "(scope='actor_private' OR project_id=?)" + clause + " ORDER BY updated_at DESC",
                params,
            ).fetchall()
            return tuple(self._candidate(conn, str(row["candidate_id"])) for row in rows)
        finally:
            conn.close()

    async def list_actor_candidates(self, actor_id: str) -> tuple[MemoryCandidate, ...]:
        return await asyncio.to_thread(self._list_actor_candidates, actor_id)

    def _list_actor_candidates(self, actor_id: str) -> tuple[MemoryCandidate, ...]:
        conn = self._storage.connect()
        try:
            rows = conn.execute(
                "SELECT candidate_id FROM memory_candidates WHERE actor_id=? ORDER BY updated_at DESC",
                (actor_id,),
            ).fetchall()
            return tuple(self._candidate(conn, str(row["candidate_id"])) for row in rows)
        finally:
            conn.close()

    async def candidate_origin(self, actor_id: str, candidate_id: str) -> tuple[str, str] | None:
        return await asyncio.to_thread(self._candidate_origin, actor_id, candidate_id)

    def _candidate_origin(self, actor_id: str, candidate_id: str) -> tuple[str, str] | None:
        """Recover the original project session for actor-private pending candidates."""

        conn = self._storage.connect()
        try:
            row = conn.execute(
                "SELECT project_id,session_id FROM memory_activity "
                "WHERE actor_id=? AND candidate_id=? AND kind=? "
                "ORDER BY created_at ASC LIMIT 1",
                (actor_id, candidate_id, MemoryActivityKind.CANDIDATE_PROPOSED.value),
            ).fetchone()
            if row is None:
                return None
            return str(row["project_id"]), str(row["session_id"])
        finally:
            conn.close()

    async def update_candidate(self, access: ProjectAccessContext, candidate_id: str, update: CandidateUpdate) -> MemoryCandidate:
        return await asyncio.to_thread(self._update_candidate, access, candidate_id, update)

    def _update_candidate(self, access: ProjectAccessContext, candidate_id: str, update: CandidateUpdate) -> MemoryCandidate:
        conn = self._storage.connect()
        try:
            row = conn.execute(
                "SELECT * FROM memory_candidates WHERE candidate_id=? AND actor_id=? AND (scope='actor_private' OR project_id=?)",
                (candidate_id, access.actor_id, access.project_id),
            ).fetchone()
            if row is None:
                raise MemoryNotFoundError("memory candidate not found")
            if row["status"] != MemoryCandidateStatus.PENDING.value:
                raise MemoryCandidateResolvedError("memory candidate is already resolved")
            if int(row["revision"]) != update.expected_revision or str(row["content_hash"]) != update.content_hash:
                raise MemoryRevisionConflictError("memory candidate changed")
            kind = MemoryKind(str(row["kind"]))
            digest = content_digest(title=update.title, content=update.content, conditions=update.applicable_conditions, kind=kind)
            now = _now()
            conn.execute(
                "UPDATE memory_candidates SET title=?,content=?,applicable_conditions=?,reason=?,revision=?,content_hash=?,updated_at=? WHERE candidate_id=?",
                (update.title, update.content, update.applicable_conditions, update.reason, int(row["revision"]) + 1, digest, now, candidate_id),
            )
            _record_activity(
                conn, access, kind=MemoryActivityKind.CANDIDATE_UPDATED,
                title=update.title, status=MemoryCandidateStatus.PENDING.value,
                candidate_id=candidate_id, created_at=now,
            )
            conn.commit()
            return self._candidate(conn, candidate_id)
        finally:
            conn.close()

    async def confirm_candidate(self, access: ProjectAccessContext, candidate_id: str, *, expected_revision: int, content_hash: str, scope: MemoryScope, verified_fact_citations: tuple[str, ...] = ()) -> tuple[MemoryRecord, MemoryRevision]:
        return await asyncio.to_thread(self._confirm_candidate, access, candidate_id, expected_revision, content_hash, scope, verified_fact_citations)

    def _confirm_candidate(self, access: ProjectAccessContext, candidate_id: str, expected_revision: int, content_hash: str, scope: MemoryScope, verified_fact_citations: tuple[str, ...]) -> tuple[MemoryRecord, MemoryRevision]:
        conn = self._storage.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM memory_candidates WHERE candidate_id=? AND actor_id=? AND (scope='actor_private' OR project_id=?)",
                (candidate_id, access.actor_id, access.project_id),
            ).fetchone()
            if row is None:
                raise MemoryNotFoundError("memory candidate not found")
            if row["status"] != MemoryCandidateStatus.PENDING.value:
                raise MemoryCandidateResolvedError("memory candidate is already resolved")
            if int(row["revision"]) != expected_revision or str(row["content_hash"]) != content_hash:
                raise MemoryRevisionConflictError("memory candidate changed")
            if scope is MemoryScope.PROJECT and access.project_id == "":
                raise MemoryScopeDeniedError("project scope is unavailable")
            project_id = access.project_id if scope is MemoryScope.PROJECT else None
            sources = _sources(conn, "memory_candidate_sources", "candidate_id", candidate_id)
            if MemoryKind(str(row["kind"])) is MemoryKind.VERIFIED_EXPERIENCE:
                candidate_facts = {
                    source.citation for source in sources
                    if source.source_kind == "verification_fact" and source.available
                }
                if not candidate_facts or not candidate_facts.intersection(verified_fact_citations):
                    raise MemorySourceDeniedError("verified experience lacks an authorized verification fact")
            # Exact content duplicates are represented as a relation instead of a second record.
            duplicate = conn.execute(
                "SELECT r.memory_id FROM memory_records r JOIN memory_revisions v ON v.memory_id=r.memory_id AND v.revision=r.active_revision "
                "WHERE r.status='active' AND r.actor_id=? AND r.scope=? AND "
                "((r.scope='project' AND r.project_id=?) OR r.scope='actor_private') AND v.content_hash=? LIMIT 1",
                (access.actor_id, scope.value, project_id, content_hash),
            ).fetchone()
            if duplicate:
                raise MemoryRevisionConflictError("matching active memory already exists")
            memory_id = f"mem-{uuid4().hex}"
            revision_id = f"mrev-{uuid4().hex}"
            now = _now()
            conn.execute(
                "INSERT INTO memory_records(memory_id,actor_id,project_id,scope,kind,status,active_revision,created_at,updated_at,last_used_at) VALUES (?,?,?,?,?,?,?,?,?,NULL)",
                (memory_id, access.actor_id, project_id, scope.value, row["kind"], MemoryRecordStatus.ACTIVE.value, 1, now, now),
            )
            conn.execute(
                "INSERT INTO memory_revisions(revision_id,memory_id,revision,actor_id,project_id,scope,kind,title,content,applicable_conditions,content_hash,confirmed_by,confirmed_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (revision_id, memory_id, 1, access.actor_id, project_id, scope.value, row["kind"], row["title"], row["content"], row["applicable_conditions"], row["content_hash"], access.actor_id, now),
            )
            for source in sources:
                if source.source_kind not in {"memory_copy", "memory_migration"}:
                    continue
                origin = conn.execute(
                    "SELECT 1 FROM memory_revisions v JOIN memory_records r ON r.memory_id=v.memory_id "
                    "WHERE v.revision_id=? AND r.actor_id=? AND r.status='active' "
                    "AND (? IS NULL OR v.content_hash=?)",
                    (source.citation, access.actor_id, source.content_hash, source.content_hash),
                ).fetchone()
                if origin is None:
                    raise MemorySourceDeniedError("memory origin is no longer authorized")
            _insert_sources(conn, "memory_revision_sources", "revision_id", revision_id, sources)
            for source in sources:
                if source.source_kind not in {"memory_copy", "memory_migration"}:
                    continue
                origin = conn.execute(
                    "SELECT r.memory_id FROM memory_revisions v JOIN memory_records r ON r.memory_id=v.memory_id "
                    "WHERE v.revision_id=? AND r.actor_id=?",
                    (source.citation, access.actor_id),
                ).fetchone()
                if origin is None or str(origin["memory_id"]) == memory_id:
                    continue
                relation = (
                    MemoryRelationKind.MIGRATED_FROM.value
                    if source.source_kind == "memory_migration"
                    else MemoryRelationKind.COPIED_FROM.value
                )
                conn.execute(
                    "INSERT OR IGNORE INTO memory_relations(memory_id,related_memory_id,relation) VALUES (?,?,?)",
                    (memory_id, origin["memory_id"], relation),
                )
                if source.source_kind == "memory_migration":
                    conn.execute(
                        "UPDATE memory_records SET status='retired',updated_at=? WHERE memory_id=? AND status='active'",
                        (now, origin["memory_id"]),
                    )
                    _queue_index(conn, str(origin["memory_id"]), None, "delete")
            conn.execute("UPDATE memory_candidates SET status='confirmed',updated_at=? WHERE candidate_id=?", (now, candidate_id))
            _queue_index(conn, memory_id, revision_id, "upsert")
            _record_activity(
                conn, access, kind=MemoryActivityKind.CANDIDATE_CONFIRMED,
                title=str(row["title"]), status=MemoryRecordStatus.ACTIVE.value,
                memory_id=memory_id, candidate_id=candidate_id, created_at=now,
            )
            conn.commit()
            record = MemoryRecord(memory_id=memory_id, actor_id=access.actor_id, project_id=project_id, scope=scope, kind=MemoryKind(str(row["kind"])), status=MemoryRecordStatus.ACTIVE, active_revision=1, created_at=_dt(now), updated_at=_dt(now))
            revision = MemoryRevision(revision_id=revision_id, memory_id=memory_id, revision=1, scope=scope, actor_id=access.actor_id, project_id=project_id, kind=MemoryKind(str(row["kind"])), title=str(row["title"]), content=str(row["content"]), applicable_conditions=str(row["applicable_conditions"]), sources=sources, content_hash=str(row["content_hash"]), confirmed_by=access.actor_id, confirmed_at=_dt(now))
            return record, revision
        except MemoryRepositoryError:
            conn.rollback()
            raise
        except sqlite3.Error as exc:
            conn.rollback()
            raise MemoryRepositoryError("memory confirmation failed") from exc
        finally:
            conn.close()

    async def reject_candidate(self, access: ProjectAccessContext, candidate_id: str, *, reason: str) -> MemoryCandidate:
        return await asyncio.to_thread(self._reject_candidate, access, candidate_id, reason)

    def _reject_candidate(self, access: ProjectAccessContext, candidate_id: str, reason: str) -> MemoryCandidate:
        conn = self._storage.connect()
        try:
            row = conn.execute("SELECT * FROM memory_candidates WHERE candidate_id=? AND actor_id=? AND (scope='actor_private' OR project_id=?)", (candidate_id, access.actor_id, access.project_id)).fetchone()
            if row is None:
                raise MemoryNotFoundError("memory candidate not found")
            if row["status"] == MemoryCandidateStatus.PENDING.value:
                now = _now()
                conn.execute("UPDATE memory_candidates SET status='rejected',reason=?,updated_at=? WHERE candidate_id=?", (reason[:1024], now, candidate_id))
                _record_activity(
                    conn, access, kind=MemoryActivityKind.CANDIDATE_REJECTED,
                    title=str(row["title"]), status=MemoryCandidateStatus.REJECTED.value,
                    candidate_id=candidate_id, created_at=now,
                )
                conn.commit()
            return self._candidate(conn, candidate_id)
        finally:
            conn.close()

    async def list_records(self, access: ProjectAccessContext) -> tuple[MemoryRecord, ...]:
        return await asyncio.to_thread(self._list_records, access)

    def _list_records(self, access: ProjectAccessContext) -> tuple[MemoryRecord, ...]:
        conn = self._storage.connect()
        try:
            rows = conn.execute("SELECT * FROM memory_records WHERE actor_id=? AND (scope='actor_private' OR project_id=?) ORDER BY updated_at DESC", (access.actor_id, access.project_id)).fetchall()
            return tuple(self._record(conn, str(row["memory_id"])) for row in rows)
        finally:
            conn.close()

    async def list_actor_records(self, actor_id: str) -> tuple[MemoryRecord, ...]:
        return await asyncio.to_thread(self._list_actor_records, actor_id)

    def _list_actor_records(self, actor_id: str) -> tuple[MemoryRecord, ...]:
        conn = self._storage.connect()
        try:
            rows = conn.execute(
                "SELECT memory_id FROM memory_records WHERE actor_id=? ORDER BY updated_at DESC",
                (actor_id,),
            ).fetchall()
            return tuple(self._record(conn, str(row["memory_id"])) for row in rows)
        finally:
            conn.close()

    async def get_record(self, access: ProjectAccessContext, memory_id: str) -> MemoryRecord | None:
        return await asyncio.to_thread(self._get_record, access, memory_id)

    def _get_record(self, access: ProjectAccessContext, memory_id: str) -> MemoryRecord | None:
        conn = self._storage.connect()
        try:
            row = conn.execute("SELECT memory_id FROM memory_records WHERE memory_id=? AND actor_id=? AND (scope='actor_private' OR project_id=?)", (memory_id, access.actor_id, access.project_id)).fetchone()
            return self._record(conn, memory_id) if row else None
        finally:
            conn.close()

    async def get_active_revision(self, access: ProjectAccessContext, memory_id: str) -> MemoryRevision | None:
        return await asyncio.to_thread(self._get_active_revision, access, memory_id)

    def _get_active_revision(self, access: ProjectAccessContext, memory_id: str) -> MemoryRevision | None:
        conn = self._storage.connect()
        try:
            row = conn.execute("SELECT r.active_revision FROM memory_records r WHERE r.memory_id=? AND r.actor_id=? AND (r.scope='actor_private' OR r.project_id=?)", (memory_id, access.actor_id, access.project_id)).fetchone()
            if row is None:
                return None
            return self._revision(conn, memory_id, int(row["active_revision"]))
        finally:
            conn.close()

    async def origin_reference_is_active(
        self, access: ProjectAccessContext, revision_id: str, content_hash: str | None,
    ) -> bool:
        return await asyncio.to_thread(
            self._origin_reference_is_active, access, revision_id, content_hash,
        )

    def _origin_reference_is_active(
        self, access: ProjectAccessContext, revision_id: str, content_hash: str | None,
    ) -> bool:
        conn = self._storage.connect()
        try:
            return conn.execute(
                "SELECT 1 FROM memory_revisions v JOIN memory_records r ON r.memory_id=v.memory_id "
                "WHERE v.revision_id=? AND r.actor_id=? AND r.status='active' "
                "AND (? IS NULL OR v.content_hash=?)",
                (revision_id, access.actor_id, content_hash, content_hash),
            ).fetchone() is not None
        finally:
            conn.close()

    async def index_entry(self, memory_id: str) -> RetrievalEntry | None:
        return await asyncio.to_thread(self._index_entry, memory_id)

    async def all_index_entries(self) -> tuple[RetrievalEntry, ...]:
        return await asyncio.to_thread(self._all_index_entries)

    def _index_entry(self, memory_id: str) -> RetrievalEntry | None:
        conn = self._storage.connect()
        try:
            row = conn.execute(
                "SELECT r.memory_id,r.actor_id,r.project_id,r.scope,v.revision_id,v.title,v.content,v.applicable_conditions,v.kind "
                "FROM memory_records r JOIN memory_revisions v ON v.memory_id=r.memory_id AND v.revision=r.active_revision "
                "WHERE r.memory_id=? AND r.status='active'", (memory_id,),
            ).fetchone()
            return self._retrieval_entry(conn, row) if row is not None else None
        finally:
            conn.close()

    def _all_index_entries(self) -> tuple[RetrievalEntry, ...]:
        conn = self._storage.connect()
        try:
            rows = conn.execute(
                "SELECT r.memory_id,r.actor_id,r.project_id,r.scope,v.revision_id,v.title,v.content,v.applicable_conditions,v.kind "
                "FROM memory_records r JOIN memory_revisions v ON v.memory_id=r.memory_id AND v.revision=r.active_revision "
                "WHERE r.status='active'"
            ).fetchall()
            return tuple(self._retrieval_entry(conn, row) for row in rows)
        finally:
            conn.close()

    @staticmethod
    def _retrieval_entry(conn: sqlite3.Connection, row: sqlite3.Row) -> RetrievalEntry:
        source = conn.execute(
            "SELECT citation FROM memory_revision_sources WHERE revision_id=? ORDER BY ordinal LIMIT 1",
            (row["revision_id"],),
        ).fetchone()
        return RetrievalEntry(
            entry_id=str(row["memory_id"]), namespace="memory", title=str(row["title"]),
            text="\n".join((str(row["content"]), str(row["applicable_conditions"]))),
            metadata={
                "memory_id": str(row["memory_id"]), "revision_id": str(row["revision_id"]),
                "scope": str(row["scope"]), "project_id": str(row["project_id"] or ""),
                "actor_id": str(row["actor_id"]), "citation": str(source["citation"] if source else ""),
            },
        )

    async def index_results(
        self, access: ProjectAccessContext, memory_ids: tuple[str, ...]
    ) -> tuple[MemorySearchResult, ...]:
        return await asyncio.to_thread(self._index_results, access, memory_ids)

    def _index_results(
        self, access: ProjectAccessContext, memory_ids: tuple[str, ...]
    ) -> tuple[MemorySearchResult, ...]:
        if not memory_ids:
            return ()
        conn = self._storage.connect()
        try:
            values: dict[str, MemorySearchResult] = {}
            for memory_id in memory_ids:
                row = conn.execute(
                    "SELECT r.memory_id,r.actor_id,r.project_id,r.scope,v.revision_id,v.title,v.content,v.applicable_conditions,v.kind "
                    "FROM memory_records r JOIN memory_revisions v ON v.memory_id=r.memory_id AND v.revision=r.active_revision "
                    "WHERE r.memory_id=? AND r.status='active' AND r.actor_id=? AND "
                    "(r.scope='actor_private' OR r.project_id=?)",
                    (memory_id, access.actor_id, access.project_id),
                ).fetchone()
                if row is None:
                    continue
                source = conn.execute(
                    "SELECT citation FROM memory_revision_sources WHERE revision_id=? ORDER BY ordinal LIMIT 1",
                    (row["revision_id"],),
                ).fetchone()
                values[memory_id] = MemorySearchResult(
                    memory_id=str(row["memory_id"]), revision_id=str(row["revision_id"]),
                    title=str(row["title"]), content=str(row["content"]),
                    applicable_conditions=str(row["applicable_conditions"]), kind=MemoryKind(str(row["kind"])),
                    scope=MemoryScope(str(row["scope"])),
                    citation=str(source["citation"] if source else "") or None, score=1.0,
                )
            return tuple(values[item] for item in memory_ids if item in values)
        finally:
            conn.close()

    async def record_used(self, access: ProjectAccessContext, memory_id: str) -> None:
        await asyncio.to_thread(self._record_used, access, memory_id)

    def _record_used(self, access: ProjectAccessContext, memory_id: str) -> None:
        conn = self._storage.connect()
        try:
            conn.execute("UPDATE memory_records SET last_used_at=? WHERE memory_id=? AND actor_id=? AND (scope='actor_private' OR project_id=?)", (_now(), memory_id, access.actor_id, access.project_id))
            conn.commit()
        finally:
            conn.close()

    async def retire(self, access: ProjectAccessContext, memory_id: str) -> MemoryRecord:
        return await asyncio.to_thread(self._retire, access, memory_id)

    def _retire(self, access: ProjectAccessContext, memory_id: str) -> MemoryRecord:
        conn = self._storage.connect()
        try:
            row = conn.execute("SELECT * FROM memory_records WHERE memory_id=? AND actor_id=? AND (scope='actor_private' OR project_id=?)", (memory_id, access.actor_id, access.project_id)).fetchone()
            if row is None:
                raise MemoryNotFoundError("memory not found")
            now = _now()
            title = self._revision(conn, memory_id, int(row["active_revision"])).title
            conn.execute("UPDATE memory_records SET status='retired',updated_at=? WHERE memory_id=?", (now, memory_id))
            _queue_index(conn, memory_id, None, "delete")
            _record_activity(
                conn, access, kind=MemoryActivityKind.MEMORY_RETIRED,
                title=title, status=MemoryRecordStatus.RETIRED.value,
                memory_id=memory_id, created_at=now,
            )
            conn.commit()
            return self._record(conn, memory_id)
        finally:
            conn.close()

    async def purge(self, access: ProjectAccessContext, memory_id: str) -> None:
        await asyncio.to_thread(self._purge, access, memory_id)

    async def is_tombstoned(self, access: ProjectAccessContext, memory_id: str) -> bool:
        return await asyncio.to_thread(self._is_tombstoned, access, memory_id)

    async def is_tombstoned_content(self, access: ProjectAccessContext, content_hash: str) -> bool:
        return await asyncio.to_thread(self._is_tombstoned_content, access, content_hash)

    def _is_tombstoned(self, access: ProjectAccessContext, memory_id: str) -> bool:
        conn = self._storage.connect()
        try:
            row = conn.execute(
                "SELECT 1 FROM memory_tombstones WHERE memory_id=? AND actor_id=? AND (project_id IS NULL OR project_id=?)",
                (memory_id, access.actor_id, access.project_id),
            ).fetchone()
            return row is not None
        finally:
            conn.close()

    def _is_tombstoned_content(self, access: ProjectAccessContext, content_hash: str) -> bool:
        conn = self._storage.connect()
        try:
            row = conn.execute(
                "SELECT 1 FROM memory_tombstones WHERE content_hash=? AND actor_id=? "
                "AND (project_id IS NULL OR project_id=?)",
                (content_hash, access.actor_id, access.project_id),
            ).fetchone()
            return row is not None
        finally:
            conn.close()

    async def get_idempotency(
        self, access: ProjectAccessContext, *, operation: str, key: str
    ) -> str | None:
        return await asyncio.to_thread(self._get_idempotency, access, operation, key)

    def _get_idempotency(self, access: ProjectAccessContext, operation: str, key: str) -> str | None:
        conn = self._storage.connect()
        try:
            row = conn.execute(
                "SELECT response_json FROM memory_idempotency WHERE actor_id=? AND project_id=? AND operation=? AND idempotency_key=?",
                (access.actor_id, access.project_id, operation, key),
            ).fetchone()
            return str(row["response_json"]) if row is not None else None
        finally:
            conn.close()

    async def save_idempotency(
        self, access: ProjectAccessContext, *, operation: str, key: str, response_json: str
    ) -> None:
        await asyncio.to_thread(self._save_idempotency, access, operation, key, response_json)

    def _save_idempotency(self, access: ProjectAccessContext, operation: str, key: str, response_json: str) -> None:
        if not key.strip() or len(key) > 256:
            raise MemoryRepositoryError("memory idempotency key is invalid")
        conn = self._storage.connect()
        try:
            conn.execute(
                "INSERT OR IGNORE INTO memory_idempotency(actor_id,project_id,operation,idempotency_key,response_json,created_at) VALUES (?,?,?,?,?,?)",
                (access.actor_id, access.project_id, operation, key, response_json, _now()),
            )
            conn.commit()
        finally:
            conn.close()

    async def revise_record(
        self, access: ProjectAccessContext, memory_id: str, value: MemoryRevisionInput
    ) -> tuple[MemoryRecord, MemoryRevision]:
        return await asyncio.to_thread(self._revise_record, access, memory_id, value)

    def _revise_record(
        self, access: ProjectAccessContext, memory_id: str, value: MemoryRevisionInput
    ) -> tuple[MemoryRecord, MemoryRevision]:
        conn = self._storage.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            record = conn.execute(
                "SELECT * FROM memory_records WHERE memory_id=? AND actor_id=? AND (scope='actor_private' OR project_id=?)",
                (memory_id, access.actor_id, access.project_id),
            ).fetchone()
            if record is None:
                raise MemoryNotFoundError("memory not found")
            if int(record["active_revision"]) != value.expected_active_revision:
                raise MemoryRevisionConflictError("memory revision changed")
            previous = self._revision(conn, memory_id, int(record["active_revision"]))
            revision_number = previous.revision + 1
            revision_id = f"mrev-{uuid4().hex}"
            now = _now()
            digest = content_digest(
                title=value.title, content=value.content,
                conditions=value.applicable_conditions, kind=value.kind,
            )
            conn.execute(
                """INSERT INTO memory_revisions(
                revision_id,memory_id,revision,actor_id,project_id,scope,kind,title,content,
                applicable_conditions,content_hash,confirmed_by,confirmed_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (revision_id, memory_id, revision_number, record["actor_id"], record["project_id"],
                 record["scope"], value.kind.value, value.title, value.content,
                 value.applicable_conditions, digest, access.actor_id, now),
            )
            _insert_sources(conn, "memory_revision_sources", "revision_id", revision_id, previous.sources)
            conn.execute(
                "UPDATE memory_records SET kind=?,active_revision=?,updated_at=? WHERE memory_id=?",
                (value.kind.value, revision_number, now, memory_id),
            )
            _queue_index(conn, memory_id, revision_id, "upsert")
            _record_activity(
                conn, access, kind=MemoryActivityKind.MEMORY_REVISED,
                title=value.title, status=MemoryRecordStatus.ACTIVE.value,
                memory_id=memory_id, created_at=now,
            )
            conn.commit()
            updated = self._record(conn, memory_id)
            return updated, self._revision(conn, memory_id, revision_number)
        except MemoryRepositoryError:
            conn.rollback()
            raise
        except sqlite3.Error as exc:
            conn.rollback()
            raise MemoryRepositoryError("memory revision failed") from exc
        finally:
            conn.close()

    def _purge(self, access: ProjectAccessContext, memory_id: str) -> None:
        conn = self._storage.connect()
        try:
            row = conn.execute("SELECT memory_id,actor_id,project_id FROM memory_records WHERE memory_id=? AND actor_id=? AND (scope='actor_private' OR project_id=?)", (memory_id, access.actor_id, access.project_id)).fetchone()
            if row is None:
                raise MemoryNotFoundError("memory not found")
            now = _now()
            revision = conn.execute(
                "SELECT content_hash,title FROM memory_revisions WHERE memory_id=? ORDER BY revision DESC LIMIT 1", (memory_id,)
            ).fetchone()
            conn.execute(
                "INSERT OR REPLACE INTO memory_tombstones(memory_id,purged_at,actor_id,project_id,content_hash) VALUES (?,?,?,?,?)",
                (memory_id, now, row["actor_id"], row["project_id"], revision["content_hash"] if revision else None),
            )
            _queue_index(conn, memory_id, None, "delete")
            _record_activity(
                conn, access, kind=MemoryActivityKind.MEMORY_PURGED,
                title=str(revision["title"] if revision else memory_id), status="purged",
                memory_id=memory_id, created_at=now,
            )
            conn.execute("DELETE FROM memory_records WHERE memory_id=?", (memory_id,))
            conn.commit()
        finally:
            conn.close()

    def _candidate(self, conn: sqlite3.Connection, candidate_id: str) -> MemoryCandidate:
        row = conn.execute("SELECT * FROM memory_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
        if row is None:
            raise MemoryNotFoundError("memory candidate not found")
        return MemoryCandidate(candidate_id=str(row["candidate_id"]), actor_id=str(row["actor_id"]), project_id=row["project_id"], scope=MemoryScope(str(row["scope"])), kind=MemoryKind(str(row["kind"])), title=str(row["title"]), content=str(row["content"]), applicable_conditions=str(row["applicable_conditions"]), sources=_sources(conn, "memory_candidate_sources", "candidate_id", candidate_id), status=MemoryCandidateStatus(str(row["status"])), revision=int(row["revision"]), content_hash=str(row["content_hash"]), proposed_by=str(row["proposed_by"]), reason=str(row["reason"]), created_at=_dt(row["created_at"]), updated_at=_dt(row["updated_at"]))

    def _revision(self, conn: sqlite3.Connection, memory_id: str, revision: int) -> MemoryRevision:
        row = conn.execute("SELECT * FROM memory_revisions WHERE memory_id=? AND revision=?", (memory_id, revision)).fetchone()
        if row is None:
            raise MemoryNotFoundError("memory revision not found")
        return MemoryRevision(revision_id=str(row["revision_id"]), memory_id=memory_id, revision=revision, scope=MemoryScope(str(row["scope"])), actor_id=str(row["actor_id"]), project_id=row["project_id"], kind=MemoryKind(str(row["kind"])), title=str(row["title"]), content=str(row["content"]), applicable_conditions=str(row["applicable_conditions"]), sources=_sources(conn, "memory_revision_sources", "revision_id", str(row["revision_id"])), content_hash=str(row["content_hash"]), confirmed_by=str(row["confirmed_by"]), confirmed_at=_dt(row["confirmed_at"]))

    def _record(self, conn: sqlite3.Connection, memory_id: str) -> MemoryRecord:
        row = conn.execute("SELECT * FROM memory_records WHERE memory_id=?", (memory_id,)).fetchone()
        if row is None:
            raise MemoryNotFoundError("memory not found")
        relations = tuple((MemoryRelationKind(str(item["relation"])), str(item["related_memory_id"])) for item in conn.execute("SELECT relation,related_memory_id FROM memory_relations WHERE memory_id=?", (memory_id,)).fetchall())
        return MemoryRecord(memory_id=memory_id, actor_id=str(row["actor_id"]), project_id=row["project_id"], scope=MemoryScope(str(row["scope"])), kind=MemoryKind(str(row["kind"])), status=MemoryRecordStatus(str(row["status"])), active_revision=int(row["active_revision"]), revisions=(self._revision(conn, memory_id, int(row["active_revision"])),), relations=relations, created_at=_dt(row["created_at"]), updated_at=_dt(row["updated_at"]), last_used_at=_dt(row["last_used_at"]))

    async def claim_index_events(
        self, *, owner: str, limit: int = 32, lease_seconds: float = 30.0
    ) -> tuple[MemoryIndexOutboxEvent, ...]:
        return await asyncio.to_thread(self._claim_index_events, owner, limit, lease_seconds)

    def _claim_index_events(self, owner: str, limit: int, lease_seconds: float) -> tuple[MemoryIndexOutboxEvent, ...]:
        if not owner.strip() or not 1 <= limit <= 256 or lease_seconds <= 0:
            raise ValueError("memory index outbox claim is invalid")
        conn = self._storage.connect()
        try:
            now = datetime.now(timezone.utc)
            expiry = (now + timedelta(seconds=lease_seconds)).isoformat()
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                "SELECT * FROM memory_index_outbox WHERE delivered_at IS NULL AND "
                "(lease_expires_at IS NULL OR lease_expires_at<=?) ORDER BY created_at,event_id LIMIT ?",
                (now.isoformat(), limit),
            ).fetchall()
            events: list[MemoryIndexOutboxEvent] = []
            for row in rows:
                updated = conn.execute(
                    "UPDATE memory_index_outbox SET lease_owner=?,lease_expires_at=?,attempts=attempts+1 "
                    "WHERE event_id=? AND delivered_at IS NULL AND (lease_expires_at IS NULL OR lease_expires_at<=?)",
                    (owner, expiry, row["event_id"], now.isoformat()),
                ).rowcount
                if updated:
                    events.append(MemoryIndexOutboxEvent(
                        event_id=str(row["event_id"]), memory_id=str(row["memory_id"]),
                        revision_id=(str(row["revision_id"]) if row["revision_id"] else None),
                        operation=str(row["operation"]), attempts=int(row["attempts"]) + 1,
                    ))
            conn.commit()
            return tuple(events)
        finally:
            conn.close()

    async def acknowledge_index_event(self, event: MemoryIndexOutboxEvent, *, owner: str) -> bool:
        return await asyncio.to_thread(self._acknowledge_index_event, event, owner)

    def _acknowledge_index_event(self, event: MemoryIndexOutboxEvent, owner: str) -> bool:
        conn = self._storage.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            claimed = conn.execute(
                "SELECT event_id FROM memory_index_outbox WHERE event_id=? AND delivered_at IS NULL AND lease_owner=?",
                (event.event_id, owner),
            ).fetchone()
            if claimed is None:
                conn.rollback()
                return False
            conn.execute(
                "UPDATE memory_index_outbox SET delivered_at=?,lease_owner=NULL,lease_expires_at=NULL,last_error=NULL WHERE event_id=? AND lease_owner=?",
                (_now(), event.event_id, owner),
            )
            conn.commit()
            return True
        except sqlite3.Error as exc:
            conn.rollback()
            try:
                conn.execute("UPDATE memory_index_outbox SET lease_owner=NULL,lease_expires_at=NULL,last_error=? WHERE event_id=? AND lease_owner=?", (str(exc)[:512], event.event_id, owner))
                conn.commit()
            except sqlite3.Error:
                pass
            return False
        finally:
            conn.close()

    async def release_index_event(
        self, event: MemoryIndexOutboxEvent, *, owner: str, error: str
    ) -> bool:
        return await asyncio.to_thread(self._release_index_event, event, owner, error)

    def _release_index_event(self, event: MemoryIndexOutboxEvent, owner: str, error: str) -> bool:
        conn = self._storage.connect()
        try:
            updated = conn.execute(
                "UPDATE memory_index_outbox SET lease_owner=NULL,lease_expires_at=NULL,last_error=? "
                "WHERE event_id=? AND delivered_at IS NULL AND lease_owner=?",
                (error[:512], event.event_id, owner),
            ).rowcount
            conn.commit()
            return bool(updated)
        finally:
            conn.close()
