"""Authoritative SQLite repository for imported project knowledge."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import struct
from uuid import uuid4

from fleetops.domain.knowledge import (
    ExtractedKnowledgeSource, KnowledgeChunk, KnowledgeDocument, KnowledgeDocumentStatus,
    KnowledgeGenerationState, KnowledgeImportJob, KnowledgeIndexGeneration, KnowledgeJobStage,
    KnowledgeJobStatus, KnowledgeReadResult, KnowledgeSourceSnapshot, KnowledgeVersion,
    KnowledgeVersionState, SemanticBuildResult, stable_section_id,
)


class KnowledgeRepositoryError(RuntimeError):
    def __init__(self, code: str, message: str = "Knowledge storage is unavailable.") -> None:
        self.code = code
        super().__init__(message)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _doc(row: sqlite3.Row) -> KnowledgeDocument:
    fields = set(row.keys())
    return KnowledgeDocument(
        document_id=str(row["document_id"]), project_id=str(row["project_id"]), title=str(row["title"]),
        media_type=str(row["media_type"]), status=KnowledgeDocumentStatus(str(row["status"])),
        active_version_id=row["active_version_id"], created_at=_dt(row["created_at"]), updated_at=_dt(row["updated_at"]),
        chunk_count=int(row["chunk_count"]) if "chunk_count" in fields else 0,
        active_version_no=int(row["active_version_no"]) if "active_version_no" in fields and row["active_version_no"] is not None else None,
        last_error_code=str(row["last_error_code"]) if "last_error_code" in fields and row["last_error_code"] is not None else None,
    )


def _version(row: sqlite3.Row) -> KnowledgeVersion:
    return KnowledgeVersion(
        version_id=str(row["version_id"]), document_id=str(row["document_id"]), version_no=int(row["version_no"]),
        source_sha256=str(row["source_sha256"]), text_sha256=str(row["text_sha256"] or "0" * 64),
        parser_id=str(row["parser_id"]), parser_version=str(row["parser_version"]),
        chunk_profile_id=str(row["chunk_profile_id"]), embedding_profile_id=str(row["embedding_profile_id"]),
        state=KnowledgeVersionState(str(row["state"])), created_at=_dt(row["created_at"]),
    )


def _job(row: sqlite3.Row) -> KnowledgeImportJob:
    return KnowledgeImportJob(
        job_id=str(row["job_id"]), project_id=str(row["project_id"]), document_id=str(row["document_id"]),
        version_id=str(row["version_id"]), stage=KnowledgeJobStage(str(row["stage"])),
        status=KnowledgeJobStatus(str(row["status"])), progress=int(row["progress"]), attempts=int(row["attempts"]),
        error_code=row["error_code"], created_at=_dt(row["created_at"]), updated_at=_dt(row["updated_at"]),
    )


def _generation(row: sqlite3.Row) -> KnowledgeIndexGeneration:
    return KnowledgeIndexGeneration(
        generation_id=str(row["generation_id"]), project_id=str(row["project_id"]),
        state=KnowledgeGenerationState(str(row["state"])), path_key=str(row["path_key"]),
        chunk_count=int(row["chunk_count"]), vector_dimension=int(row["vector_dimension"]) if row["vector_dimension"] is not None else None,
        embedding_profile_id=str(row["embedding_profile_id"]),
        created_at=_dt(row["created_at"]), published_at=_dt(row["published_at"]),
    )


class SQLiteKnowledgeRepository:
    """The sole owner of Knowledge authority; FTS and vector files are projections."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()
        self.path = self.root / "knowledge.sqlite3"

    def _connect(self) -> sqlite3.Connection:
        self.root.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    async def initialize(self) -> None:
        await asyncio.to_thread(self._initialize)

    def _initialize(self) -> None:
        conn = self._connect()
        try:
            conn.executescript("""
            CREATE TABLE IF NOT EXISTS knowledge_schema(version INTEGER NOT NULL);
            INSERT INTO knowledge_schema(version) SELECT 1 WHERE NOT EXISTS (SELECT 1 FROM knowledge_schema);
            CREATE TABLE IF NOT EXISTS knowledge_sources(
              source_sha256 TEXT PRIMARY KEY, storage_key TEXT NOT NULL, media_type TEXT NOT NULL,
              byte_count INTEGER NOT NULL CHECK(byte_count > 0), display_name TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS knowledge_documents(
              document_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, title TEXT NOT NULL, media_type TEXT NOT NULL,
              status TEXT NOT NULL CHECK(status IN ('processing','ready','degraded','archived','failed')),
              active_version_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_knowledge_documents_project_status ON knowledge_documents(project_id,status);
            CREATE TABLE IF NOT EXISTS knowledge_versions(
              version_id TEXT PRIMARY KEY, document_id TEXT NOT NULL REFERENCES knowledge_documents(document_id) ON DELETE CASCADE,
              version_no INTEGER NOT NULL, source_sha256 TEXT NOT NULL REFERENCES knowledge_sources(source_sha256),
              text_sha256 TEXT, parser_id TEXT NOT NULL, parser_version TEXT NOT NULL,
              chunk_profile_id TEXT NOT NULL, embedding_profile_id TEXT NOT NULL,
              state TEXT NOT NULL CHECK(state IN ('pending','active','degraded','historical','archived','failed')),
              created_at TEXT NOT NULL, UNIQUE(document_id,version_no)
            );
            CREATE INDEX IF NOT EXISTS idx_knowledge_versions_document ON knowledge_versions(document_id,state);
            CREATE TABLE IF NOT EXISTS knowledge_sections(
              section_id TEXT PRIMARY KEY, version_id TEXT NOT NULL REFERENCES knowledge_versions(version_id) ON DELETE CASCADE,
              ordinal INTEGER NOT NULL, location_label TEXT NOT NULL, heading TEXT NOT NULL, text TEXT NOT NULL,
              UNIQUE(version_id,ordinal)
            );
            CREATE TABLE IF NOT EXISTS knowledge_chunks(
              chunk_id TEXT PRIMARY KEY, citation_id TEXT UNIQUE NOT NULL,
              version_id TEXT NOT NULL REFERENCES knowledge_versions(version_id) ON DELETE CASCADE,
              ordinal INTEGER NOT NULL, section_id TEXT NOT NULL REFERENCES knowledge_sections(section_id) ON DELETE CASCADE,
              text TEXT NOT NULL, text_sha256 TEXT NOT NULL, token_count INTEGER NOT NULL,
              previous_chunk_id TEXT, next_chunk_id TEXT, UNIQUE(version_id,ordinal)
            );
            CREATE INDEX IF NOT EXISTS idx_knowledge_chunks_version ON knowledge_chunks(version_id,ordinal);
            CREATE INDEX IF NOT EXISTS idx_knowledge_chunks_citation ON knowledge_chunks(citation_id);
            CREATE TABLE IF NOT EXISTS knowledge_import_jobs(
              job_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, document_id TEXT NOT NULL REFERENCES knowledge_documents(document_id) ON DELETE CASCADE,
              version_id TEXT NOT NULL REFERENCES knowledge_versions(version_id) ON DELETE CASCADE,
              stage TEXT NOT NULL, status TEXT NOT NULL, progress INTEGER NOT NULL CHECK(progress BETWEEN 0 AND 100),
              lease_owner TEXT, lease_expires_at TEXT, attempts INTEGER NOT NULL DEFAULT 0,
              next_attempt_at TEXT, error_code TEXT, idempotency_key TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
              UNIQUE(project_id,idempotency_key)
            );
            CREATE INDEX IF NOT EXISTS idx_knowledge_jobs_ready ON knowledge_import_jobs(status,lease_expires_at,created_at);
            CREATE TABLE IF NOT EXISTS knowledge_embedding_cache(
              text_sha256 TEXT NOT NULL, embedding_profile_id TEXT NOT NULL, dimension INTEGER NOT NULL,
              vector_blob BLOB NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(text_sha256,embedding_profile_id)
            );
            CREATE TABLE IF NOT EXISTS knowledge_index_generations(
              generation_id TEXT PRIMARY KEY, project_id TEXT NOT NULL,
              state TEXT NOT NULL CHECK(state IN ('building','active','failed','superseded')),
              path_key TEXT NOT NULL, chunk_count INTEGER NOT NULL, vector_dimension INTEGER,
              embedding_profile_id TEXT NOT NULL DEFAULT '',
              created_at TEXT NOT NULL, published_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_knowledge_generations_project ON knowledge_index_generations(project_id,state);
            CREATE TABLE IF NOT EXISTS knowledge_project_state(
              project_id TEXT PRIMARY KEY, active_generation_id TEXT,
              content_revision INTEGER NOT NULL DEFAULT 0, indexed_revision INTEGER NOT NULL DEFAULT 0,
              revision INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS knowledge_projection_jobs(
              project_id TEXT PRIMARY KEY, reason TEXT NOT NULL,
              desired_content_revision INTEGER NOT NULL, desired_embedding_profile_id TEXT,
              status TEXT NOT NULL CHECK(status IN ('queued','running','retry','ready')),
              lease_owner TEXT, lease_expires_at TEXT, attempts INTEGER NOT NULL DEFAULT 0,
              next_attempt_at TEXT, error_code TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_knowledge_projection_jobs_ready ON knowledge_projection_jobs(status,next_attempt_at,lease_expires_at);
            CREATE TABLE IF NOT EXISTS knowledge_idempotency(
              project_id TEXT NOT NULL, operation TEXT NOT NULL, idempotency_key TEXT NOT NULL,
              response_json TEXT NOT NULL, created_at TEXT NOT NULL,
              PRIMARY KEY(project_id,operation,idempotency_key)
            );
            """)
            version = int(conn.execute("SELECT version FROM knowledge_schema LIMIT 1").fetchone()["version"])
            if version > 3:
                raise RuntimeError("knowledge schema version is newer than this FleetOps build")
            job_columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(knowledge_import_jobs)")}
            if "next_attempt_at" not in job_columns:
                conn.execute("ALTER TABLE knowledge_import_jobs ADD COLUMN next_attempt_at TEXT")
            generation_columns = {
                str(row["name"])
                for row in conn.execute("PRAGMA table_info(knowledge_index_generations)")
            }
            if "embedding_profile_id" not in generation_columns:
                conn.execute(
                    "ALTER TABLE knowledge_index_generations ADD COLUMN embedding_profile_id TEXT NOT NULL DEFAULT ''"
                )
            projection_columns = {
                str(row["name"])
                for row in conn.execute("PRAGMA table_info(knowledge_projection_jobs)")
            }
            if "desired_embedding_profile_id" not in projection_columns:
                conn.execute(
                    "ALTER TABLE knowledge_projection_jobs ADD COLUMN desired_embedding_profile_id TEXT"
                )
            if version < 3:
                conn.execute("UPDATE knowledge_schema SET version=3")
            conn.commit()
        finally:
            conn.close()

    async def create_import(self, access, *, source: KnowledgeSourceSnapshot, title: str, replace_document_id: str | None, idempotency_key: str, chunk_profile_id: str, embedding_profile_id: str) -> KnowledgeImportJob:
        return await asyncio.to_thread(self._create_import, access.project_id, source, title, replace_document_id, idempotency_key, chunk_profile_id, embedding_profile_id)

    def _create_import(self, project_id: str, source: KnowledgeSourceSnapshot, title: str, replace_document_id: str | None, idempotency_key: str, chunk_profile_id: str, embedding_profile_id: str) -> KnowledgeImportJob:
        if not idempotency_key or len(idempotency_key) > 256:
            raise KnowledgeRepositoryError("idempotency_required")
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            replay = conn.execute("SELECT * FROM knowledge_import_jobs WHERE project_id=? AND idempotency_key=?", (project_id, idempotency_key)).fetchone()
            if replay is not None:
                return _job(replay)
            duplicate = conn.execute(
                "SELECT d.document_id FROM knowledge_documents d JOIN knowledge_versions v ON v.document_id=d.document_id "
                "WHERE d.project_id=? AND v.source_sha256=? AND d.status != 'archived' LIMIT 1", (project_id, source.source_sha256),
            ).fetchone()
            if duplicate is not None and replace_document_id is None:
                active = conn.execute("SELECT * FROM knowledge_import_jobs WHERE document_id=? ORDER BY created_at DESC LIMIT 1", (duplicate["document_id"],)).fetchone()
                if active is not None:
                    return _job(active)
                raise KnowledgeRepositoryError("knowledge_duplicate", "This file is already imported in the current project.")
            now = _now()
            conn.execute("INSERT OR IGNORE INTO knowledge_sources(source_sha256,storage_key,media_type,byte_count,display_name,created_at) VALUES (?,?,?,?,?,?)", (source.source_sha256, source.storage_key, source.media_type, source.byte_count, source.display_name, now))
            if replace_document_id:
                existing = conn.execute("SELECT * FROM knowledge_documents WHERE document_id=? AND project_id=?", (replace_document_id, project_id)).fetchone()
                if existing is None:
                    raise KnowledgeRepositoryError("knowledge_not_found")
                document_id = replace_document_id
                version_no = int(conn.execute("SELECT COALESCE(MAX(version_no),0)+1 AS value FROM knowledge_versions WHERE document_id=?", (document_id,)).fetchone()["value"])
            else:
                document_id = "kdoc_" + uuid4().hex
                version_no = 1
                conn.execute("INSERT INTO knowledge_documents(document_id,project_id,title,media_type,status,active_version_id,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)", (document_id, project_id, title[:512] or source.display_name, source.media_type, "processing", None, now, now))
            version_id = "kver_" + uuid4().hex
            conn.execute("INSERT INTO knowledge_versions(version_id,document_id,version_no,source_sha256,text_sha256,parser_id,parser_version,chunk_profile_id,embedding_profile_id,state,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)", (version_id, document_id, version_no, source.source_sha256, None, "pending", "", chunk_profile_id, embedding_profile_id, "pending", now))
            job_id = "kjob_" + uuid4().hex
            conn.execute("INSERT INTO knowledge_import_jobs(job_id,project_id,document_id,version_id,stage,status,progress,attempts,error_code,idempotency_key,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (job_id, project_id, document_id, version_id, "queued", "queued", 0, 0, None, idempotency_key, now, now))
            conn.execute("INSERT OR IGNORE INTO knowledge_project_state(project_id) VALUES (?)", (project_id,))
            conn.commit()
            return _job(conn.execute("SELECT * FROM knowledge_import_jobs WHERE job_id=?", (job_id,)).fetchone())
        except KnowledgeRepositoryError:
            conn.rollback(); raise
        except sqlite3.Error as exc:
            conn.rollback(); raise KnowledgeRepositoryError("knowledge_storage_unavailable") from exc
        finally:
            conn.close()

    async def claim_job(self, worker_id: str, lease_seconds: int) -> KnowledgeImportJob | None:
        return await asyncio.to_thread(self._claim_job, worker_id, lease_seconds)

    def _claim_job(self, worker_id: str, lease_seconds: int) -> KnowledgeImportJob | None:
        conn = self._connect(); now = datetime.now(timezone.utc); expiry = (now + timedelta(seconds=lease_seconds)).isoformat()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM knowledge_import_jobs WHERE (status='queued' OR (status='retry' AND (next_attempt_at IS NULL OR next_attempt_at<=?)) OR (status='running' AND (lease_expires_at IS NULL OR lease_expires_at<?))) ORDER BY created_at LIMIT 1", (now.isoformat(), now.isoformat())).fetchone()
            if row is None:
                conn.commit(); return None
            conn.execute("UPDATE knowledge_import_jobs SET status='running',lease_owner=?,lease_expires_at=?,next_attempt_at=NULL,attempts=attempts+1,updated_at=? WHERE job_id=?", (worker_id, expiry, now.isoformat(), row["job_id"]))
            conn.commit(); return _job(conn.execute("SELECT * FROM knowledge_import_jobs WHERE job_id=?", (row["job_id"],)).fetchone())
        finally:
            conn.close()

    async def update_job(self, job_id: str, *, stage: str, status: str, progress: int, error_code: str | None = None, retry: bool = False) -> None:
        await asyncio.to_thread(self._update_job, job_id, stage, status, progress, error_code, retry)

    def _update_job(self, job_id: str, stage: str, status: str, progress: int, error_code: str | None, retry: bool) -> None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT attempts FROM knowledge_import_jobs WHERE job_id=?", (job_id,)).fetchone()
            delay = min(300, 2 ** min(8, int(row["attempts"]) if row else 0)) if retry and status == "retry" else None
            next_attempt = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat() if delay else None
            conn.execute("UPDATE knowledge_import_jobs SET stage=?,status=?,progress=?,error_code=?,lease_owner=CASE WHEN ? THEN NULL ELSE lease_owner END,lease_expires_at=CASE WHEN ? THEN NULL ELSE lease_expires_at END,next_attempt_at=?,updated_at=? WHERE job_id=?", (stage, status, max(0,min(100,progress)), error_code, int(retry), int(retry), next_attempt, _now(), job_id)); conn.commit()
        finally: conn.close()

    async def fail_job(self, job_id: str, *, stage: str, error_code: str) -> None:
        await asyncio.to_thread(self._fail_job, job_id, stage, error_code)

    def _fail_job(self, job_id: str, stage: str, error_code: str) -> None:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT document_id FROM knowledge_import_jobs WHERE job_id=?", (job_id,)).fetchone()
            if row is None:
                conn.commit()
                return
            document_id = str(row["document_id"])
            conn.execute("UPDATE knowledge_import_jobs SET stage=?,status='failed',error_code=?,lease_owner=NULL,lease_expires_at=NULL,updated_at=? WHERE job_id=?", (stage, error_code, _now(), job_id))
            # A replacement keeps the prior active document searchable. Only a document
            # with no published version becomes failed as a user-visible document state.
            conn.execute("UPDATE knowledge_documents SET status='failed',updated_at=? WHERE document_id=? AND active_version_id IS NULL", (_now(), document_id))
            conn.execute("UPDATE knowledge_versions SET state='failed' WHERE version_id=(SELECT version_id FROM knowledge_import_jobs WHERE job_id=?)", (job_id,))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    async def job(self, project_id: str, job_id: str) -> KnowledgeImportJob | None:
        return await asyncio.to_thread(self._job, project_id, job_id)

    def _job(self, project_id: str, job_id: str) -> KnowledgeImportJob | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM knowledge_import_jobs WHERE job_id=? AND project_id=?", (job_id, project_id)).fetchone()
            return _job(row) if row else None
        finally: conn.close()

    async def pending_version_source(self, job: KnowledgeImportJob) -> KnowledgeSourceSnapshot:
        return await asyncio.to_thread(self._pending_version_source, job)

    def _pending_version_source(self, job: KnowledgeImportJob) -> KnowledgeSourceSnapshot:
        conn = self._connect()
        try:
            row = conn.execute("SELECT s.* FROM knowledge_versions v JOIN knowledge_sources s ON s.source_sha256=v.source_sha256 WHERE v.version_id=? AND v.document_id=?", (job.version_id,job.document_id)).fetchone()
            if row is None: raise KnowledgeRepositoryError("knowledge_not_found")
            return KnowledgeSourceSnapshot(str(row["source_sha256"]),str(row["storage_key"]),str(row["media_type"]),int(row["byte_count"]),str(row["display_name"]),_dt(row["created_at"]))
        finally: conn.close()

    async def pending_document_metadata(self, project_id: str, document_id: str, version_id: str) -> tuple[str, int]:
        return await asyncio.to_thread(self._pending_document_metadata, project_id, document_id, version_id)

    def _pending_document_metadata(self, project_id: str, document_id: str, version_id: str) -> tuple[str, int]:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT d.title,v.version_no FROM knowledge_documents d JOIN knowledge_versions v ON v.document_id=d.document_id "
                "WHERE d.project_id=? AND d.document_id=? AND v.version_id=?",
                (project_id, document_id, version_id),
            ).fetchone()
            if row is None:
                raise KnowledgeRepositoryError("knowledge_not_found")
            return str(row["title"]), int(row["version_no"])
        finally:
            conn.close()

    async def embedding_profile_for_version(self, version_id: str) -> str:
        return await asyncio.to_thread(self._embedding_profile_for_version, version_id)

    def _embedding_profile_for_version(self, version_id: str) -> str:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT embedding_profile_id FROM knowledge_versions WHERE version_id=?",
                (version_id,),
            ).fetchone()
            if row is None:
                raise KnowledgeRepositoryError("knowledge_not_found")
            return str(row["embedding_profile_id"])
        finally:
            conn.close()

    async def store_extraction(self, job: KnowledgeImportJob, extracted: ExtractedKnowledgeSource, chunks: tuple[KnowledgeChunk, ...]) -> None:
        await asyncio.to_thread(self._store_extraction, job, extracted, chunks)

    def _store_extraction(self, job: KnowledgeImportJob, extracted: ExtractedKnowledgeSource, chunks: tuple[KnowledgeChunk, ...]) -> None:
        conn=self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM knowledge_sections WHERE version_id=?",(job.version_id,))
            conn.execute("UPDATE knowledge_versions SET text_sha256=?,parser_id=?,parser_version=? WHERE version_id=?",(extracted.text_sha256,extracted.parser_id,extracted.parser_version,job.version_id))
            for ordinal,(location,heading,text) in enumerate(extracted.sections):
                section_id=stable_section_id(job.version_id, ordinal)
                conn.execute("INSERT INTO knowledge_sections(section_id,version_id,ordinal,location_label,heading,text) VALUES (?,?,?,?,?,?)",(section_id,job.version_id,ordinal,location,heading,text))
            if len({chunk.chunk_id for chunk in chunks}) != len(chunks): raise KnowledgeRepositoryError("knowledge_chunk_duplicate")
            conn.executemany("INSERT INTO knowledge_chunks(chunk_id,citation_id,version_id,ordinal,section_id,text,text_sha256,token_count,previous_chunk_id,next_chunk_id) VALUES (?,?,?,?,?,?,?,?,?,?)", ((item.chunk_id,item.citation_id,job.version_id,item.ordinal,item.section_id,item.text,item.text_sha256,item.token_count,item.previous_chunk_id,item.next_chunk_id) for item in chunks))
            conn.commit()
        except Exception:
            conn.rollback(); raise
        finally: conn.close()

    async def add_generation(self, result: SemanticBuildResult, project_id: str) -> None:
        await asyncio.to_thread(self._add_generation,result,project_id)
    def _add_generation(self,result: SemanticBuildResult,project_id:str)->None:
        conn=self._connect()
        try:
            conn.execute("INSERT OR REPLACE INTO knowledge_index_generations(generation_id,project_id,state,path_key,chunk_count,vector_dimension,embedding_profile_id,created_at,published_at) VALUES (?,?,?,?,?,?,?,?,NULL)",(result.generation_id,project_id,"building",result.path_key,result.chunk_count,result.dimension,result.embedding_profile_id,_now()));conn.commit()
        finally: conn.close()

    async def publish_version(self, project_id: str, version_id: str, generation_id: str | None, *, expected_content_revision: int | None = None) -> None:
        await asyncio.to_thread(self._publish_version,project_id,version_id,generation_id,expected_content_revision)
    def _publish_version(self,project_id:str,version_id:str,generation_id:str|None,expected_content_revision:int|None=None)->None:
        conn=self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row=conn.execute("SELECT v.*,d.document_id,d.status AS document_status FROM knowledge_versions v JOIN knowledge_documents d ON d.document_id=v.document_id WHERE v.version_id=? AND d.project_id=?",(version_id,project_id)).fetchone()
            if row is None: raise KnowledgeRepositoryError("knowledge_not_found")
            if str(row["document_status"]) == "archived":
                raise KnowledgeRepositoryError("knowledge_document_archived")
            document_id=str(row["document_id"]); previous=conn.execute("SELECT active_version_id FROM knowledge_documents WHERE document_id=?",(document_id,)).fetchone()["active_version_id"]
            if previous and previous!=version_id: conn.execute("UPDATE knowledge_versions SET state='historical' WHERE version_id=?",(previous,))
            state="active" if generation_id else "degraded"; doc_status="ready" if generation_id else "degraded"
            conn.execute("UPDATE knowledge_versions SET state=? WHERE version_id=?",(state,version_id))
            conn.execute("UPDATE knowledge_documents SET status=?,active_version_id=?,updated_at=? WHERE document_id=?",(doc_status,version_id,_now(),document_id))
            project=conn.execute("SELECT content_revision FROM knowledge_project_state WHERE project_id=?",(project_id,)).fetchone()
            if project is None:
                raise KnowledgeRepositoryError("knowledge_project_state_missing")
            if generation_id and expected_content_revision is not None and int(project["content_revision"]) != expected_content_revision:
                raise KnowledgeRepositoryError("knowledge_generation_stale")
            revision=int(project["content_revision"])+1
            if generation_id:
                conn.execute("UPDATE knowledge_index_generations SET state='superseded' WHERE project_id=? AND state='active'",(project_id,))
                conn.execute("UPDATE knowledge_index_generations SET state='active',published_at=? WHERE generation_id=? AND project_id=?",(_now(),generation_id,project_id))
                conn.execute("UPDATE knowledge_project_state SET active_generation_id=?,content_revision=?,indexed_revision=?,revision=revision+1 WHERE project_id=?",(generation_id,revision,revision,project_id))
            else:
                conn.execute("UPDATE knowledge_project_state SET content_revision=?,revision=revision+1 WHERE project_id=?",(revision,project_id))
            conn.execute("UPDATE knowledge_import_jobs SET stage='ready',status=?,progress=100,lease_owner=NULL,lease_expires_at=NULL,updated_at=? WHERE version_id=?",("ready" if generation_id else "degraded",_now(),version_id))
            conn.commit()
        except Exception:
            conn.rollback();raise
        finally:conn.close()

    async def list_active_chunks(self,project_id:str)->tuple[KnowledgeChunk,...]: return await asyncio.to_thread(self._list_active_chunks,project_id)
    def _list_active_chunks(self,project_id:str)->tuple[KnowledgeChunk,...]:
        conn=self._connect()
        try:
            rows=conn.execute("SELECT c.*,d.project_id,d.document_id,d.title,d.active_version_id,v.version_no,s.location_label FROM knowledge_chunks c JOIN knowledge_versions v ON v.version_id=c.version_id JOIN knowledge_documents d ON d.document_id=v.document_id JOIN knowledge_sections s ON s.section_id=c.section_id WHERE d.project_id=? AND d.status IN ('ready','degraded') AND d.active_version_id=c.version_id ORDER BY d.document_id,v.version_no,c.ordinal",(project_id,)).fetchall();return tuple(self._chunk(row) for row in rows)
        finally:conn.close()

    async def list_all_active_chunks(self) -> tuple[KnowledgeChunk, ...]:
        return await asyncio.to_thread(self._list_all_active_chunks)

    def _list_all_active_chunks(self) -> tuple[KnowledgeChunk, ...]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT c.*,d.project_id,d.document_id,d.title,d.active_version_id,v.version_no,s.location_label "
                "FROM knowledge_chunks c JOIN knowledge_versions v ON v.version_id=c.version_id "
                "JOIN knowledge_documents d ON d.document_id=v.document_id "
                "JOIN knowledge_sections s ON s.section_id=c.section_id "
                "WHERE d.status IN ('ready','degraded') AND d.active_version_id=c.version_id "
                "ORDER BY d.project_id,d.document_id,v.version_no,c.ordinal"
            ).fetchall()
            return tuple(self._chunk(row) for row in rows)
        finally:
            conn.close()

    async def staged_fts_chunks(self, project_id: str, version_id: str) -> tuple[KnowledgeChunk, ...]:
        """Build an FTS snapshot that keeps the current version searchable until publish."""
        return await asyncio.to_thread(self._staged_fts_chunks, project_id, version_id)

    def _staged_fts_chunks(self, project_id: str, version_id: str) -> tuple[KnowledgeChunk, ...]:
        conn = self._connect()
        try:
            pending = conn.execute(
                "SELECT v.document_id FROM knowledge_versions v JOIN knowledge_documents d ON d.document_id=v.document_id "
                "WHERE v.version_id=? AND d.project_id=?",
                (version_id, project_id),
            ).fetchone()
            if pending is None:
                raise KnowledgeRepositoryError("knowledge_not_found")
            document_id = str(pending["document_id"])
            rows = conn.execute(
                "SELECT c.*,d.project_id,d.document_id,d.title,v.version_no,s.location_label "
                "FROM knowledge_chunks c JOIN knowledge_versions v ON v.version_id=c.version_id "
                "JOIN knowledge_documents d ON d.document_id=v.document_id "
                "JOIN knowledge_sections s ON s.section_id=c.section_id "
                "WHERE (d.status IN ('ready','degraded') AND d.active_version_id=c.version_id) "
                "OR (d.project_id=? AND d.document_id=? AND c.version_id=?) "
                "ORDER BY d.project_id,d.document_id,v.version_no,c.ordinal",
                (project_id, document_id, version_id),
            ).fetchall()
            return tuple(self._chunk(row) for row in rows)
        finally:
            conn.close()

    async def chunks_for_generation(self, project_id: str, version_id: str) -> tuple[KnowledgeChunk, ...]:
        return await asyncio.to_thread(self._chunks_for_generation, project_id, version_id)

    def _chunks_for_generation(self, project_id: str, version_id: str) -> tuple[KnowledgeChunk, ...]:
        """Stage a replacement without including the version it will supersede."""
        conn = self._connect()
        try:
            pending = conn.execute("SELECT document_id FROM knowledge_versions WHERE version_id=?", (version_id,)).fetchone()
            if pending is None:
                raise KnowledgeRepositoryError("knowledge_not_found")
            document_id = str(pending["document_id"])
            rows = conn.execute(
                "SELECT c.*,d.project_id,d.document_id,d.title,v.version_no,s.location_label "
                "FROM knowledge_chunks c JOIN knowledge_versions v ON v.version_id=c.version_id "
                "JOIN knowledge_documents d ON d.document_id=v.document_id "
                "JOIN knowledge_sections s ON s.section_id=c.section_id "
                "WHERE d.project_id=? AND ((d.document_id=? AND c.version_id=?) "
                "OR (d.document_id!=? AND d.status IN ('ready','degraded') AND d.active_version_id=c.version_id)) "
                "ORDER BY d.document_id,v.version_no,c.ordinal",
                (project_id, document_id, version_id, document_id),
            ).fetchall()
            return tuple(self._chunk(row) for row in rows)
        finally:
            conn.close()

    async def generation_input(self, project_id: str, version_id: str) -> tuple[tuple[KnowledgeChunk, ...], int]:
        return await asyncio.to_thread(self._generation_input, project_id, version_id)

    def _generation_input(self, project_id: str, version_id: str) -> tuple[tuple[KnowledgeChunk, ...], int]:
        conn = self._connect()
        try:
            conn.execute("BEGIN")
            state = conn.execute("SELECT content_revision FROM knowledge_project_state WHERE project_id=?", (project_id,)).fetchone()
            if state is None:
                raise KnowledgeRepositoryError("knowledge_project_state_missing")
            chunks = self._chunks_for_generation(project_id, version_id)
            conn.commit()
            return chunks, int(state["content_revision"])
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    async def publish_generation(self, project_id: str, generation_id: str, *, expected_content_revision: int) -> None:
        await asyncio.to_thread(self._publish_generation, project_id, generation_id, expected_content_revision)

    def _publish_generation(self, project_id: str, generation_id: str, expected_content_revision: int) -> None:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            state = conn.execute("SELECT content_revision FROM knowledge_project_state WHERE project_id=?", (project_id,)).fetchone()
            generation = conn.execute("SELECT 1 FROM knowledge_index_generations WHERE generation_id=? AND project_id=? AND state='building'", (generation_id, project_id)).fetchone()
            if state is None or generation is None:
                raise KnowledgeRepositoryError("knowledge_not_found")
            if int(state["content_revision"]) != expected_content_revision:
                raise KnowledgeRepositoryError("knowledge_generation_stale")
            conn.execute("UPDATE knowledge_index_generations SET state='superseded' WHERE project_id=? AND state='active'", (project_id,))
            conn.execute("UPDATE knowledge_index_generations SET state='active',published_at=? WHERE generation_id=?", (_now(), generation_id))
            conn.execute("UPDATE knowledge_project_state SET active_generation_id=?,indexed_revision=?,revision=revision+1 WHERE project_id=?", (generation_id, expected_content_revision, project_id))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    async def mark_project_indexed_empty(self, project_id: str, *, expected_content_revision: int) -> None:
        await asyncio.to_thread(self._mark_project_indexed_empty, project_id, expected_content_revision)

    def _mark_project_indexed_empty(self, project_id: str, expected_content_revision: int) -> None:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            state = conn.execute("SELECT content_revision FROM knowledge_project_state WHERE project_id=?", (project_id,)).fetchone()
            if state is None:
                raise KnowledgeRepositoryError("knowledge_not_found")
            if int(state["content_revision"]) != expected_content_revision:
                raise KnowledgeRepositoryError("knowledge_generation_stale")
            conn.execute("UPDATE knowledge_index_generations SET state='superseded' WHERE project_id=? AND state='active'", (project_id,))
            conn.execute("UPDATE knowledge_project_state SET active_generation_id=NULL,indexed_revision=?,revision=revision+1 WHERE project_id=?", (expected_content_revision, project_id))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    async def schedule_projection_rebuild(
        self, project_id: str, *, reason: str, embedding_profile_id: str | None = None
    ) -> None:
        await asyncio.to_thread(
            self._schedule_projection_rebuild, project_id, reason, embedding_profile_id
        )

    def _schedule_projection_rebuild(
        self, project_id: str, reason: str, embedding_profile_id: str | None
    ) -> None:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            state = conn.execute("SELECT content_revision FROM knowledge_project_state WHERE project_id=?", (project_id,)).fetchone()
            if state is None:
                raise KnowledgeRepositoryError("knowledge_project_state_missing")
            now = _now()
            conn.execute(
                "INSERT INTO knowledge_projection_jobs(project_id,reason,desired_content_revision,desired_embedding_profile_id,status,lease_owner,lease_expires_at,attempts,next_attempt_at,error_code,created_at,updated_at) "
                "VALUES (?,?,?,?,'queued',NULL,NULL,0,NULL,NULL,?,?) "
                "ON CONFLICT(project_id) DO UPDATE SET reason=excluded.reason,desired_content_revision=excluded.desired_content_revision,"
                "desired_embedding_profile_id=excluded.desired_embedding_profile_id,status='queued',lease_owner=NULL,lease_expires_at=NULL,"
                "next_attempt_at=NULL,error_code=NULL,updated_at=excluded.updated_at",
                (project_id, reason[:128], int(state["content_revision"]), embedding_profile_id, now, now),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    async def claim_projection_rebuild(self, worker_id: str, lease_seconds: int) -> tuple[str, int, str | None] | None:
        return await asyncio.to_thread(self._claim_projection_rebuild, worker_id, lease_seconds)

    def _claim_projection_rebuild(self, worker_id: str, lease_seconds: int) -> tuple[str, int, str | None] | None:
        conn = self._connect()
        now = datetime.now(timezone.utc)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM knowledge_projection_jobs WHERE status='queued' "
                "OR (status='retry' AND (next_attempt_at IS NULL OR next_attempt_at<=?)) "
                "OR (status='running' AND (lease_expires_at IS NULL OR lease_expires_at<?)) "
                "ORDER BY updated_at LIMIT 1",
                (now.isoformat(), now.isoformat()),
            ).fetchone()
            if row is None:
                conn.commit()
                return None
            conn.execute(
                "UPDATE knowledge_projection_jobs SET status='running',lease_owner=?,lease_expires_at=?,next_attempt_at=NULL,attempts=attempts+1,updated_at=? WHERE project_id=?",
                (worker_id, (now + timedelta(seconds=lease_seconds)).isoformat(), now.isoformat(), row["project_id"]),
            )
            conn.commit()
            return (
                str(row["project_id"]),
                int(row["desired_content_revision"]),
                str(row["desired_embedding_profile_id"])
                if row["desired_embedding_profile_id"] is not None else None,
            )
        finally:
            conn.close()

    async def complete_projection_rebuild(self, project_id: str, content_revision: int, worker_id: str) -> None:
        await asyncio.to_thread(self._complete_projection_rebuild, project_id, content_revision, worker_id)

    def _complete_projection_rebuild(self, project_id: str, content_revision: int, worker_id: str) -> None:
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE knowledge_projection_jobs SET status='ready',lease_owner=NULL,lease_expires_at=NULL,error_code=NULL,updated_at=? "
                "WHERE project_id=? AND desired_content_revision=? AND lease_owner=?",
                (_now(), project_id, content_revision, worker_id),
            )
            conn.commit()
        finally:
            conn.close()

    async def retry_projection_rebuild(self, project_id: str, content_revision: int, worker_id: str, *, error_code: str) -> None:
        await asyncio.to_thread(self._retry_projection_rebuild, project_id, content_revision, worker_id, error_code)

    def _retry_projection_rebuild(self, project_id: str, content_revision: int, worker_id: str, error_code: str) -> None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT attempts FROM knowledge_projection_jobs WHERE project_id=? AND desired_content_revision=? AND lease_owner=?",
                (project_id, content_revision, worker_id),
            ).fetchone()
            if row is None:
                conn.commit()
                return
            delay = min(300, 2 ** min(8, int(row["attempts"])))
            conn.execute(
                "UPDATE knowledge_projection_jobs SET status='retry',lease_owner=NULL,lease_expires_at=NULL,next_attempt_at=?,error_code=?,updated_at=? "
                "WHERE project_id=? AND desired_content_revision=? AND lease_owner=?",
                ((datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat(), error_code[:128], _now(), project_id, content_revision, worker_id),
            )
            conn.commit()
        finally:
            conn.close()

    def _chunk(self,row:sqlite3.Row)->KnowledgeChunk:
        return KnowledgeChunk(str(row["chunk_id"]),str(row["citation_id"]),str(row["project_id"]),str(row["document_id"]),str(row["version_id"]),int(row["version_no"]),str(row["section_id"]),int(row["ordinal"]),str(row["title"]),str(row["location_label"]),str(row["text"]),str(row["text_sha256"]),int(row["token_count"]),row["previous_chunk_id"],row["next_chunk_id"])

    async def active_generation(self,project_id:str)->KnowledgeIndexGeneration|None:return await asyncio.to_thread(self._active_generation,project_id)
    def _active_generation(self,project_id:str)->KnowledgeIndexGeneration|None:
        conn=self._connect()
        try:
            row=conn.execute("SELECT g.* FROM knowledge_project_state p JOIN knowledge_index_generations g ON g.generation_id=p.active_generation_id WHERE p.project_id=? AND p.content_revision=p.indexed_revision AND g.state='active'",(project_id,)).fetchone();return _generation(row) if row else None
        finally:conn.close()

    async def chunks_by_ids(self,project_id:str,chunk_ids:tuple[str,...],*,active_only:bool=True)->tuple[KnowledgeChunk,...]:return await asyncio.to_thread(self._chunks_by_ids,project_id,chunk_ids,active_only)
    def _chunks_by_ids(self,project_id:str,chunk_ids:tuple[str,...],active_only:bool)->tuple[KnowledgeChunk,...]:
        if not chunk_ids:return ()
        conn=self._connect()
        try:
            placeholders=','.join('?' for _ in chunk_ids); clause=" AND d.active_version_id=c.version_id AND d.status IN ('ready','degraded')" if active_only else ""
            rows=conn.execute(f"SELECT c.*,d.project_id,d.document_id,d.title,v.version_no,s.location_label FROM knowledge_chunks c JOIN knowledge_versions v ON v.version_id=c.version_id JOIN knowledge_documents d ON d.document_id=v.document_id JOIN knowledge_sections s ON s.section_id=c.section_id WHERE d.project_id=? AND c.chunk_id IN ({placeholders}){clause}",(project_id,*chunk_ids)).fetchall();by_id={str(row['chunk_id']):self._chunk(row) for row in rows};return tuple(by_id[value] for value in chunk_ids if value in by_id)
        finally:conn.close()

    async def read_citation(self,project_id:str,citation_id:str)->KnowledgeReadResult|None:return await asyncio.to_thread(self._read_citation,project_id,citation_id)
    def _read_citation(self,project_id:str,citation_id:str)->KnowledgeReadResult|None:
        conn=self._connect()
        try:
            row=conn.execute("SELECT c.*,d.project_id,d.title,d.media_type,v.version_no,s.location_label FROM knowledge_chunks c JOIN knowledge_versions v ON v.version_id=c.version_id JOIN knowledge_documents d ON d.document_id=v.document_id JOIN knowledge_sections s ON s.section_id=c.section_id WHERE d.project_id=? AND c.citation_id=?",(project_id,citation_id)).fetchone()
            if row is None:return None
            before=conn.execute("SELECT text FROM knowledge_chunks WHERE chunk_id=?",(row['previous_chunk_id'],)).fetchone() if row['previous_chunk_id'] else None;after=conn.execute("SELECT text FROM knowledge_chunks WHERE chunk_id=?",(row['next_chunk_id'],)).fetchone() if row['next_chunk_id'] else None
            parts=[str(before['text'])] if before else [];parts.append(str(row['text']));parts.extend([str(after['text'])] if after else [])
            used=0;bounded=[]
            for part in parts:
                remain=16*1024-used
                if remain<=0:break
                encoded=part.encode('utf-8')[:remain];value=encoded.decode('utf-8','ignore');bounded.append(value);used+=len(value.encode('utf-8'))
            citation=f"[知识库：{row['title']} v{row['version_no']} · {row['location_label']}]";return KnowledgeReadResult(citation,str(row['title']),int(row['version_no']),str(row['location_label']),'\n\n'.join(bounded),str(row['media_type']))
        finally:conn.close()

    async def list_documents(self,project_id:str,*,status:str|None=None,media_type:str|None=None,query:str="")->tuple[KnowledgeDocument,...]:return await asyncio.to_thread(self._list_documents,project_id,status,media_type,query)
    def _list_documents(self,project_id:str,status:str|None,media_type:str|None,query:str)->tuple[KnowledgeDocument,...]:
        conn=self._connect()
        try:
            clauses=['d.project_id=?'];params=[project_id]
            if status:clauses.append('d.status=?');params.append(status)
            if media_type:clauses.append('d.media_type=?');params.append(media_type)
            if query:clauses.append('d.title LIKE ?');params.append('%'+query[:512]+'%')
            rows=conn.execute(
                'SELECT d.*, '
                '(SELECT COUNT(*) FROM knowledge_chunks c WHERE c.version_id=d.active_version_id) AS chunk_count, '
                '(SELECT v.version_no FROM knowledge_versions v WHERE v.version_id=d.active_version_id) AS active_version_no, '
                "CASE WHEN d.status='failed' THEN (SELECT j.error_code FROM knowledge_import_jobs j WHERE j.document_id=d.document_id AND j.status='failed' ORDER BY j.updated_at DESC LIMIT 1) END AS last_error_code "
                'FROM knowledge_documents d WHERE '+' AND '.join(clauses)+' ORDER BY d.updated_at DESC,d.document_id',
                params,
            ).fetchall();return tuple(_doc(row) for row in rows)
        finally:conn.close()

    async def duplicate_document_id(self, project_id: str, source_sha256: str) -> str | None:
        return await asyncio.to_thread(self._duplicate_document_id, project_id, source_sha256)

    def _duplicate_document_id(self, project_id: str, source_sha256: str) -> str | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT d.document_id FROM knowledge_documents d JOIN knowledge_versions v ON v.document_id=d.document_id "
                "WHERE d.project_id=? AND v.source_sha256=? AND d.status!='archived' ORDER BY d.updated_at DESC LIMIT 1",
                (project_id, source_sha256),
            ).fetchone()
            return str(row["document_id"]) if row else None
        finally:
            conn.close()

    async def referenced_source_storage_keys(self) -> tuple[str, ...]:
        return await asyncio.to_thread(self._referenced_source_storage_keys)

    def _referenced_source_storage_keys(self) -> tuple[str, ...]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT DISTINCT s.storage_key FROM knowledge_sources s JOIN knowledge_versions v ON v.source_sha256=s.source_sha256"
            ).fetchall()
            return tuple(str(row["storage_key"]) for row in rows)
        finally:
            conn.close()

    async def document_detail(self,project_id:str,document_id:str):return await asyncio.to_thread(self._document_detail,project_id,document_id)
    def _document_detail(self,project_id:str,document_id:str):
        conn=self._connect()
        try:
            docrow=conn.execute(
                'SELECT d.*, '
                '(SELECT COUNT(*) FROM knowledge_chunks c WHERE c.version_id=d.active_version_id) AS chunk_count, '
                '(SELECT v.version_no FROM knowledge_versions v WHERE v.version_id=d.active_version_id) AS active_version_no, '
                "CASE WHEN d.status='failed' THEN (SELECT j.error_code FROM knowledge_import_jobs j WHERE j.document_id=d.document_id AND j.status='failed' ORDER BY j.updated_at DESC LIMIT 1) END AS last_error_code "
                'FROM knowledge_documents d WHERE d.project_id=? AND d.document_id=?',
                (project_id,document_id),
            ).fetchone()
            if not docrow:return None
            versions=tuple(_version(row) for row in conn.execute('SELECT * FROM knowledge_versions WHERE document_id=? ORDER BY version_no DESC',(document_id,)).fetchall())
            chunk_rows=conn.execute("SELECT c.*,d.project_id,d.document_id,d.title,v.version_no,s.location_label FROM knowledge_chunks c JOIN knowledge_versions v ON v.version_id=c.version_id JOIN knowledge_documents d ON d.document_id=v.document_id JOIN knowledge_sections s ON s.section_id=c.section_id WHERE d.document_id=? ORDER BY v.version_no DESC,c.ordinal LIMIT 100",(document_id,)).fetchall()
            generation=self._active_generation(project_id);return _doc(docrow),versions,tuple(self._chunk(row) for row in chunk_rows),generation
        finally:conn.close()

    async def archive(self,project_id:str,document_id:str)->tuple[str,...]:return await asyncio.to_thread(self._archive,project_id,document_id)
    def _archive(self,project_id:str,document_id:str)->tuple[str,...]:
        conn=self._connect()
        try:
            conn.execute('BEGIN IMMEDIATE');doc=conn.execute('SELECT active_version_id FROM knowledge_documents WHERE project_id=? AND document_id=?',(project_id,document_id)).fetchone()
            if not doc:raise KnowledgeRepositoryError('knowledge_not_found')
            rows=conn.execute('SELECT chunk_id FROM knowledge_chunks WHERE version_id=?',(doc['active_version_id'],)).fetchall() if doc['active_version_id'] else []
            conn.execute("UPDATE knowledge_documents SET status='archived',updated_at=? WHERE document_id=?",(_now(),document_id))
            conn.execute("UPDATE knowledge_versions SET state='archived' WHERE document_id=? AND state IN ('active','degraded')",(document_id,))
            conn.execute("UPDATE knowledge_import_jobs SET status='failed',error_code='knowledge_archived',lease_owner=NULL,lease_expires_at=NULL,updated_at=? WHERE document_id=? AND status IN ('queued','retry','running')", (_now(), document_id))
            conn.execute('UPDATE knowledge_project_state SET content_revision=content_revision+1,revision=revision+1 WHERE project_id=?',(project_id,));conn.commit();return tuple(str(row['chunk_id']) for row in rows)
        except Exception:conn.rollback();raise
        finally:conn.close()

    async def restore(self,project_id:str,document_id:str,*,idempotency_key:str)->KnowledgeImportJob:return await asyncio.to_thread(self._restore,project_id,document_id,idempotency_key)
    def _restore(self,project_id:str,document_id:str,idempotency_key:str)->KnowledgeImportJob:
        conn=self._connect()
        try:
            row=conn.execute("SELECT d.*,v.source_sha256,v.chunk_profile_id,v.embedding_profile_id FROM knowledge_documents d JOIN knowledge_versions v ON v.version_id=d.active_version_id WHERE d.project_id=? AND d.document_id=? AND d.status='archived'",(project_id,document_id)).fetchone()
            if not row:raise KnowledgeRepositoryError('knowledge_not_found')
            source=conn.execute('SELECT * FROM knowledge_sources WHERE source_sha256=?',(row['source_sha256'],)).fetchone(); snapshot=KnowledgeSourceSnapshot(str(source['source_sha256']),str(source['storage_key']),str(source['media_type']),int(source['byte_count']),str(source['display_name']),_dt(source['created_at']))
        finally:conn.close()
        class Access: pass
        access=Access();access.project_id=project_id
        return self._create_import(project_id,snapshot,str(row['title']),document_id,idempotency_key,str(row['chunk_profile_id']),str(row['embedding_profile_id']))

    async def rebuild(self, project_id: str, document_id: str, *, idempotency_key: str) -> KnowledgeImportJob:
        return await asyncio.to_thread(self._rebuild, project_id, document_id, idempotency_key)

    async def projects_requiring_profile_rebuild(self, embedding_profile_id: str) -> tuple[str, ...]:
        return await asyncio.to_thread(self._projects_requiring_profile_rebuild, embedding_profile_id)

    def _projects_requiring_profile_rebuild(self, embedding_profile_id: str) -> tuple[str, ...]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT DISTINCT d.project_id FROM knowledge_documents d "
                "LEFT JOIN knowledge_project_state s ON s.project_id=d.project_id "
                "LEFT JOIN knowledge_index_generations g ON g.generation_id=s.active_generation_id "
                "WHERE d.status IN ('ready','degraded') AND (g.generation_id IS NULL "
                "OR g.embedding_profile_id!=? OR s.indexed_revision!=s.content_revision) "
                "ORDER BY d.project_id",
                (embedding_profile_id,),
            ).fetchall()
            return tuple(str(row["project_id"]) for row in rows)
        finally:
            conn.close()

    async def profile_rebuild_in_progress(self, embedding_profile_id: str) -> bool:
        return await asyncio.to_thread(
            self._profile_rebuild_in_progress, embedding_profile_id
        )

    def _profile_rebuild_in_progress(self, embedding_profile_id: str) -> bool:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT 1 FROM knowledge_projection_jobs "
                "WHERE desired_embedding_profile_id=? AND status IN ('queued','running','retry') LIMIT 1",
                (embedding_profile_id,),
            ).fetchone()
            return row is not None
        finally:
            conn.close()

    def _rebuild(self, project_id: str, document_id: str, idempotency_key: str) -> KnowledgeImportJob:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT d.*,v.source_sha256,v.chunk_profile_id,v.embedding_profile_id "
                "FROM knowledge_documents d JOIN knowledge_versions v ON v.version_id=("
                "SELECT version_id FROM knowledge_versions WHERE document_id=d.document_id ORDER BY version_no DESC LIMIT 1) "
                "WHERE d.project_id=? AND d.document_id=? AND d.status!='archived'",
                (project_id, document_id),
            ).fetchone()
            if not row:
                raise KnowledgeRepositoryError("knowledge_not_found")
            source = conn.execute("SELECT * FROM knowledge_sources WHERE source_sha256=?", (row["source_sha256"],)).fetchone()
            if source is None:
                raise KnowledgeRepositoryError("knowledge_source_missing")
            snapshot = KnowledgeSourceSnapshot(str(source["source_sha256"]), str(source["storage_key"]), str(source["media_type"]), int(source["byte_count"]), str(source["display_name"]), _dt(source["created_at"]))
            return self._create_import(project_id, snapshot, str(row["title"]), document_id, idempotency_key, str(row["chunk_profile_id"]), str(row["embedding_profile_id"]))
        finally:
            conn.close()

    async def purge(self,project_id:str,document_id:str)->tuple[KnowledgeSourceSnapshot,...]:return await asyncio.to_thread(self._purge,project_id,document_id)
    def _purge(self,project_id:str,document_id:str)->tuple[KnowledgeSourceSnapshot,...]:
        conn=self._connect()
        try:
            conn.execute('BEGIN IMMEDIATE');row=conn.execute("SELECT * FROM knowledge_documents WHERE project_id=? AND document_id=?",(project_id,document_id)).fetchone()
            if not row:raise KnowledgeRepositoryError('knowledge_not_found')
            source_rows=conn.execute("SELECT s.* FROM knowledge_sources s JOIN knowledge_versions v ON v.source_sha256=s.source_sha256 WHERE v.document_id=?",(document_id,)).fetchall();conn.execute('DELETE FROM knowledge_documents WHERE document_id=?',(document_id,));unreferenced=[]
            for source in source_rows:
                refs=conn.execute('SELECT 1 FROM knowledge_versions WHERE source_sha256=? LIMIT 1',(source['source_sha256'],)).fetchone()
                if not refs:
                    conn.execute('DELETE FROM knowledge_sources WHERE source_sha256=?',(source['source_sha256'],));unreferenced.append(KnowledgeSourceSnapshot(str(source['source_sha256']),str(source['storage_key']),str(source['media_type']),int(source['byte_count']),str(source['display_name']),_dt(source['created_at'])))
            conn.execute("UPDATE knowledge_index_generations SET state='superseded' WHERE project_id=? AND state='active'", (project_id,))
            conn.execute("UPDATE knowledge_project_state SET active_generation_id=NULL,content_revision=content_revision+1,revision=revision+1 WHERE project_id=?", (project_id,))
            conn.commit();return tuple(unreferenced)
        except Exception:conn.rollback();raise
        finally:conn.close()

    async def cached_embeddings(self,text_hashes:tuple[str,...],embedding_profile_id:str)->dict[str,tuple[float,...]]:return await asyncio.to_thread(self._cached_embeddings,text_hashes,embedding_profile_id)
    def _cached_embeddings(self,text_hashes:tuple[str,...],embedding_profile_id:str)->dict[str,tuple[float,...]]:
        if not text_hashes:return {}
        conn=self._connect()
        try:
            placeholders=','.join('?' for _ in text_hashes);rows=conn.execute(f'SELECT * FROM knowledge_embedding_cache WHERE embedding_profile_id=? AND text_sha256 IN ({placeholders})',(embedding_profile_id,*text_hashes)).fetchall();result={}
            for row in rows:
                data=bytes(row['vector_blob']);dimension=int(row['dimension'])
                if len(data)!=dimension*4:continue
                result[str(row['text_sha256'])]=tuple(struct.unpack('<'+str(dimension)+'f',data))
            return result
        finally:conn.close()
    async def put_cached_embedding(self,text_sha256:str,embedding_profile_id:str,vector:tuple[float,...])->None:await asyncio.to_thread(self._put_cached_embedding,text_sha256,embedding_profile_id,vector)
    def _put_cached_embedding(self,text_sha256:str,embedding_profile_id:str,vector:tuple[float,...])->None:
        if not 1 <= len(vector) <= 100_000:raise KnowledgeRepositoryError('embedding_dimension_invalid')
        conn=self._connect()
        try:conn.execute('INSERT OR REPLACE INTO knowledge_embedding_cache(text_sha256,embedding_profile_id,dimension,vector_blob,created_at) VALUES (?,?,?,?,?)',(text_sha256,embedding_profile_id,len(vector),struct.pack('<'+str(len(vector))+'f',*vector),_now()));conn.commit()
        finally:conn.close()

    async def idempotency_response(self, project_id: str, operation: str, key: str) -> dict[str, object] | None:
        return await asyncio.to_thread(self._idempotency_response, project_id, operation, key)

    def _idempotency_response(self, project_id: str, operation: str, key: str) -> dict[str, object] | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT response_json FROM knowledge_idempotency WHERE project_id=? AND operation=? AND idempotency_key=?", (project_id, operation, key)).fetchone()
            return json.loads(str(row["response_json"])) if row is not None else None
        finally:
            conn.close()

    async def save_idempotency_response(self, project_id: str, operation: str, key: str, response: dict[str, object]) -> None:
        await asyncio.to_thread(self._save_idempotency_response, project_id, operation, key, response)

    def _save_idempotency_response(self, project_id: str, operation: str, key: str, response: dict[str, object]) -> None:
        conn = self._connect()
        try:
            conn.execute("INSERT OR IGNORE INTO knowledge_idempotency(project_id,operation,idempotency_key,response_json,created_at) VALUES (?,?,?,?,?)", (project_id, operation, key, json.dumps(response, sort_keys=True, ensure_ascii=False), _now()))
            conn.commit()
        finally:
            conn.close()
