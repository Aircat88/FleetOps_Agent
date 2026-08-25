"""Domain facts for the governed, user-controlled Memory module.

Memory is deliberately separate from Session history and Project Profile.  The
types in this module contain no storage or retrieval implementation details.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import StrEnum
import hashlib
import json
from typing import Any


class MemoryScope(StrEnum):
    PROJECT = "project"
    ACTOR_PRIVATE = "actor_private"


class MemoryKind(StrEnum):
    USER_PREFERENCE = "user_preference"
    WORKING_FEEDBACK = "working_feedback"
    PROJECT_CONTEXT = "project_context"
    REFERENCE = "reference"
    VERIFIED_EXPERIENCE = "verified_experience"


class MemoryCandidateStatus(StrEnum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    EXPIRED = "expired"


class MemoryRecordStatus(StrEnum):
    ACTIVE = "active"
    CONTRADICTED = "contradicted"
    SUPERSEDED = "superseded"
    RETIRED = "retired"


class MemoryRelationKind(StrEnum):
    DUPLICATE = "duplicate"
    COPIED_FROM = "copied_from"
    CONTRADICTS = "contradicts"
    SUPERSEDES = "supersedes"
    MIGRATED_FROM = "migrated_from"


class MemoryActivityKind(StrEnum):
    CANDIDATE_PROPOSED = "candidate_proposed"
    CANDIDATE_UPDATED = "candidate_updated"
    CANDIDATE_CONFIRMED = "candidate_confirmed"
    CANDIDATE_REJECTED = "candidate_rejected"
    MEMORY_REVISED = "memory_revised"
    MEMORY_RETIRED = "memory_retired"
    MEMORY_PURGED = "memory_purged"


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("memory timestamps must be UTC aware")
    return value


def content_digest(*, title: str, content: str, conditions: str, kind: MemoryKind) -> str:
    payload = json.dumps(
        {"title": title, "content": content, "conditions": conditions, "kind": kind.value},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class MemorySourceRef:
    """Opaque, permission-checked pointer to an authoritative source."""

    source_kind: str
    citation: str
    content_hash: str | None = None
    version: str | None = None
    available: bool = True

    def __post_init__(self) -> None:
        if not self.source_kind.strip() or not self.citation.strip():
            raise ValueError("memory source kind and citation must not be blank")
        if len(self.citation.encode("utf-8")) > 512:
            raise ValueError("memory source citation is too long")
        if self.content_hash is not None and len(self.content_hash) != 64:
            raise ValueError("memory source content hash must be sha256")


@dataclass(frozen=True, slots=True)
class MemoryCandidate:
    candidate_id: str
    actor_id: str
    project_id: str | None
    scope: MemoryScope
    kind: MemoryKind
    title: str
    content: str
    applicable_conditions: str
    sources: tuple[MemorySourceRef, ...]
    status: MemoryCandidateStatus
    revision: int
    content_hash: str
    proposed_by: str
    reason: str
    created_at: datetime
    updated_at: datetime

    def __post_init__(self) -> None:
        if not self.candidate_id.strip() or not self.actor_id.strip():
            raise ValueError("candidate identity must not be blank")
        if self.scope is MemoryScope.PROJECT and not self.project_id:
            raise ValueError("project candidates require project_id")
        if self.scope is MemoryScope.ACTOR_PRIVATE and self.project_id is not None:
            raise ValueError("actor-private candidates cannot bind project_id")
        if not self.title.strip() or not self.content.strip():
            raise ValueError("memory candidate title and content must not be blank")
        if len(self.title.encode("utf-8")) > 256 or len(self.content.encode("utf-8")) > 16 * 1024:
            raise ValueError("memory candidate exceeds content limits")
        if self.revision < 1 or len(self.content_hash) != 64:
            raise ValueError("invalid candidate revision or hash")
        _utc(self.created_at)
        _utc(self.updated_at)


@dataclass(frozen=True, slots=True)
class MemoryRevision:
    revision_id: str
    memory_id: str
    revision: int
    scope: MemoryScope
    actor_id: str
    project_id: str | None
    kind: MemoryKind
    title: str
    content: str
    applicable_conditions: str
    sources: tuple[MemorySourceRef, ...]
    content_hash: str
    confirmed_by: str
    confirmed_at: datetime

    def __post_init__(self) -> None:
        if self.scope is MemoryScope.PROJECT and not self.project_id:
            raise ValueError("project revision requires project_id")
        if self.scope is MemoryScope.ACTOR_PRIVATE and self.project_id is not None:
            raise ValueError("actor-private revision cannot bind project_id")
        if self.revision < 1 or len(self.content_hash) != 64:
            raise ValueError("invalid memory revision")
        _utc(self.confirmed_at)


@dataclass(frozen=True, slots=True)
class MemoryRecord:
    memory_id: str
    actor_id: str
    project_id: str | None
    scope: MemoryScope
    kind: MemoryKind
    status: MemoryRecordStatus
    active_revision: int
    revisions: tuple[MemoryRevision, ...] = ()
    relations: tuple[tuple[MemoryRelationKind, str], ...] = ()
    created_at: datetime | None = None
    updated_at: datetime | None = None
    last_used_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.scope is MemoryScope.PROJECT and not self.project_id:
            raise ValueError("project record requires project_id")
        if self.scope is MemoryScope.ACTOR_PRIVATE and self.project_id is not None:
            raise ValueError("actor-private record cannot bind project_id")
        if self.active_revision < 1:
            raise ValueError("active revision must be positive")
        for value in (self.created_at, self.updated_at, self.last_used_at):
            if value is not None:
                _utc(value)


@dataclass(frozen=True, slots=True)
class MemoryActivity:
    activity_id: str
    session_id: str
    actor_id: str
    project_id: str
    kind: MemoryActivityKind
    title: str
    status: str
    memory_id: str | None
    candidate_id: str | None
    created_at: datetime

    def __post_init__(self) -> None:
        if not all((self.activity_id, self.session_id, self.actor_id, self.project_id, self.title, self.status)):
            raise ValueError("memory activity fields must not be blank")
        if self.memory_id is None and self.candidate_id is None:
            raise ValueError("memory activity must reference a record or candidate")
        _utc(self.created_at)


@dataclass(frozen=True, slots=True)
class MemoryHint:
    memory_id: str
    revision_id: str
    title: str
    summary: str
    scope: MemoryScope
    age_days: int
    citation: str | None = None


@dataclass(frozen=True, slots=True)
class MemorySearchResult:
    memory_id: str
    revision_id: str
    title: str
    content: str
    applicable_conditions: str
    kind: MemoryKind
    scope: MemoryScope
    citation: str | None
    score: float
    historical: bool = True


def source_json(source: MemorySourceRef) -> dict[str, Any]:
    return {
        "source_kind": source.source_kind,
        "citation": source.citation,
        "content_hash": source.content_hash,
        "version": source.version,
        "available": source.available,
    }


def source_from_json(value: dict[str, Any]) -> MemorySourceRef:
    return MemorySourceRef(
        source_kind=str(value["source_kind"]),
        citation=str(value["citation"]),
        content_hash=value.get("content_hash"),
        version=value.get("version"),
        available=bool(value.get("available", True)),
    )
