"""SQLite FTS5 trigram retrieval provider.

Only derived entries live here.  The provider is disposable: deleting the
database and calling ``rebuild`` cannot delete Memory facts.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re
import sqlite3
import time

from fleetops.application.ports.retrieval import (
    RetrievalEntry,
    RetrievalFilter,
    RetrievalHit,
    RetrievalIndexPort,
)


class RetrievalProviderError(RuntimeError):
    pass


_QUERY_TERM_RE = re.compile(r"[\u3400-\u9fff]+|[A-Za-z0-9_]+")


def _query_terms(query: str) -> list[str]:
    return [term for term in _QUERY_TERM_RE.findall(query) if term]


def _fts_match_expression(query: str) -> str:
    """Split natural-language punctuation before building a bound FTS query."""

    terms = [term for term in _query_terms(query) if len(term) >= 3]
    if not terms:
        terms = [term for term in query.split() if len(term) >= 3]
    return " OR ".join(f'"{term.replace(chr(34), "")}"' for term in terms)


class SQLiteFTS5IndexProvider(RetrievalIndexPort):
    def __init__(self, path: Path, *, namespace: str = "memory") -> None:
        self.path = Path(path)
        self.namespace = namespace
        self.degraded = False
        self.degraded_code: str | None = None
        self._initialized = False

    async def initialize(self) -> None:
        await asyncio.to_thread(self._initialize_sync)

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _initialize_sync(self) -> None:
        conn = self._connect()
        try:
            try:
                conn.execute(
                    "CREATE VIRTUAL TABLE IF NOT EXISTS retrieval_fts USING fts5("
                    "entry_id UNINDEXED, namespace UNINDEXED, title, text, "
                    "scope UNINDEXED, project_id UNINDEXED, actor_id UNINDEXED, metadata_json UNINDEXED, "
                    "tokenize='trigram')"
                )
                conn.execute("INSERT INTO retrieval_fts(retrieval_fts) VALUES('integrity-check')")
            except sqlite3.OperationalError as exc:
                self.degraded = True
                self.degraded_code = "fts_tokenizer_unavailable"
                if "trigram" not in str(exc).lower():
                    raise
            conn.commit()
            self._initialized = True
        finally:
            conn.close()

    async def upsert(self, entries: tuple[RetrievalEntry, ...]) -> None:
        if not self._initialized:
            await self.initialize()
        if not entries:
            return
        await asyncio.to_thread(self._upsert_sync, entries)

    def _upsert_sync(self, entries: tuple[RetrievalEntry, ...]) -> None:
        if self.degraded:
            return
        conn = self._connect()
        try:
            for item in entries:
                if item.namespace != self.namespace:
                    raise ValueError("retrieval namespace mismatch")
                metadata = dict(item.metadata)
                conn.execute("DELETE FROM retrieval_fts WHERE entry_id=?", (item.entry_id,))
                conn.execute(
                    "INSERT INTO retrieval_fts(entry_id, namespace, title, text, scope, project_id, actor_id, metadata_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        item.entry_id,
                        item.namespace,
                        item.title,
                        item.text,
                        metadata.get("scope", ""),
                        metadata.get("project_id"),
                        metadata.get("actor_id"),
                        json.dumps(metadata, sort_keys=True, ensure_ascii=False),
                    ),
                )
            conn.commit()
        finally:
            conn.close()

    async def delete(self, entry_ids: tuple[str, ...]) -> None:
        if not entry_ids or self.degraded:
            return
        await asyncio.to_thread(self._delete_sync, entry_ids)

    def _delete_sync(self, entry_ids: tuple[str, ...]) -> None:
        conn = self._connect()
        try:
            conn.executemany("DELETE FROM retrieval_fts WHERE entry_id=?", ((value,) for value in entry_ids))
            conn.commit()
        finally:
            conn.close()

    async def rebuild(self, entries: tuple[RetrievalEntry, ...]) -> None:
        if not self._initialized:
            await self.initialize()
        await asyncio.to_thread(self._rebuild_sync, entries)

    def _rebuild_sync(self, entries: tuple[RetrievalEntry, ...]) -> None:
        if self.degraded:
            return
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM retrieval_fts")
            for item in entries:
                if item.namespace != self.namespace:
                    raise ValueError("retrieval namespace mismatch")
                metadata = dict(item.metadata)
                conn.execute(
                    "INSERT INTO retrieval_fts(entry_id, namespace, title, text, scope, project_id, actor_id, metadata_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (item.entry_id, item.namespace, item.title, item.text,
                     metadata.get("scope", ""), metadata.get("project_id"),
                     metadata.get("actor_id"), json.dumps(metadata, sort_keys=True, ensure_ascii=False)),
                )
            conn.execute("INSERT INTO retrieval_fts(retrieval_fts) VALUES('integrity-check')")
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    async def query(
        self,
        *,
        namespace: str,
        query: str,
        filters: RetrievalFilter,
        limit: int = 10,
        deadline_ms: int = 100,
        max_bytes: int = 16 * 1024,
    ) -> tuple[RetrievalHit, ...]:
        if not self._initialized:
            await self.initialize()
        if namespace != self.namespace:
            return ()
        query = query.strip()
        if not query or self.degraded or limit <= 0 or max_bytes <= 0:
            return ()
        return await asyncio.to_thread(
            self._query_sync, namespace, query[:512], filters, min(limit, 200), deadline_ms, max_bytes
        )

    def _query_sync(
        self, namespace: str, query: str, filters: RetrievalFilter, limit: int,
        deadline_ms: int, max_bytes: int
    ) -> tuple[RetrievalHit, ...]:
        started = time.monotonic()
        conn = self._connect()
        try:
            # FTS5 MATCH is bound as a parameter; no model text is interpolated.
            match = _fts_match_expression(query)
            query_terms = _query_terms(query)
            has_cjk_pair = any(
                all("\u3400" <= char <= "\u9fff" for char in term)
                and len(term) >= 2
                for term in query_terms
            )
            if not match and not has_cjk_pair:
                return ()
            rows = conn.execute(
                "SELECT entry_id,title,text,metadata_json,bm25(retrieval_fts) AS rank "
                "FROM retrieval_fts WHERE namespace=? AND retrieval_fts MATCH ? "
                "AND scope=? ORDER BY rank LIMIT ?",
                (namespace, match, filters.scope, limit * 4),
            ).fetchall() if match else []
            if not rows:
                # Trigram FTS cannot match two-character Chinese terms such as
                # '姓名'. Fall back to bound substring predicates for those
                # terms so natural-language identity queries remain useful.
                like_terms = list(dict.fromkeys(
                    pair
                    for term in query_terms
                    if all("\u3400" <= char <= "\u9fff" for char in term)
                    for start in range(len(term) - 1)
                    for pair in (term[start:start + 2],)
                ))
                if like_terms:
                    clauses = " OR ".join("(title LIKE ? OR text LIKE ?)" for _ in like_terms)
                    params: list[object] = [namespace, filters.scope]
                    params.extend(value for term in like_terms for value in (f"%{term}%", f"%{term}%"))
                    params.append(limit * 4)
                    rows = conn.execute(
                        "SELECT entry_id,title,text,metadata_json,0.0 AS rank "
                        f"FROM retrieval_fts WHERE namespace=? AND scope=? AND ({clauses}) LIMIT ?",
                        params,
                    ).fetchall()
            result: list[RetrievalHit] = []
            used = 0
            for row in rows:
                if (time.monotonic() - started) * 1000 > max(1, deadline_ms):
                    break
                metadata = json.loads(row["metadata_json"])
                if filters.scope == "project" and metadata.get("project_id") != filters.project_id:
                    continue
                if filters.scope == "actor_private" and metadata.get("actor_id") != filters.actor_id:
                    continue
                snippet = str(row["text"])[:512]
                size = len(snippet.encode("utf-8")) + len(str(row["title"]).encode("utf-8"))
                if used + size > max_bytes:
                    break
                used += size
                result.append(RetrievalHit(
                    entry_id=str(row["entry_id"]), title=str(row["title"]),
                    snippet=snippet, score=float(-row["rank"]), metadata=metadata,
                ))
                if len(result) >= limit:
                    break
            return tuple(result)
        finally:
            conn.close()
