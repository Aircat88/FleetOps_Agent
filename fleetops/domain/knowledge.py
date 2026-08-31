"""Storage-neutral facts for project-scoped imported knowledge."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
import hashlib
import re
from typing import Literal


class KnowledgeDocumentStatus(StrEnum):
    PROCESSING = "processing"
    READY = "ready"
    DEGRADED = "degraded"
    ARCHIVED = "archived"
    FAILED = "failed"


class KnowledgeVersionState(StrEnum):
    PENDING = "pending"
    ACTIVE = "active"
    DEGRADED = "degraded"
    HISTORICAL = "historical"
    ARCHIVED = "archived"
    FAILED = "failed"


class KnowledgeJobStage(StrEnum):
    QUEUED = "queued"
    EXTRACTING = "extracting"
    CHUNKING = "chunking"
    LEXICAL_INDEXING = "lexical_indexing"
    EMBEDDING = "embedding"
    PUBLISHING = "publishing"
    READY = "ready"


class KnowledgeJobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    RETRY = "retry"
    READY = "ready"
    DEGRADED = "degraded"
    FAILED = "failed"


class KnowledgeGenerationState(StrEnum):
    BUILDING = "building"
    ACTIVE = "active"
    FAILED = "failed"
    SUPERSEDED = "superseded"


def utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("knowledge timestamps must be UTC aware")
    return value


def normalized_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def stable_chunk_id(version_id: str, section_id: str, ordinal: int, text: str) -> str:
    payload = "\x1f".join((version_id, section_id, str(ordinal), normalized_text(text)))
    return "kch_" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def stable_section_id(version_id: str, ordinal: int) -> str:
    return "ksec_" + hashlib.sha256(f"{version_id}\x1f{ordinal}".encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class KnowledgeSourceSnapshot:
    source_sha256: str
    storage_key: str
    media_type: str
    byte_count: int
    display_name: str
    created_at: datetime

    def __post_init__(self) -> None:
        if len(self.source_sha256) != 64 or not self.storage_key or self.byte_count <= 0:
            raise ValueError("invalid knowledge source snapshot")
        utc(self.created_at)


@dataclass(frozen=True, slots=True)
class KnowledgeSection:
    section_id: str
    version_id: str
    ordinal: int
    location_label: str
    heading: str
    text: str

    def __post_init__(self) -> None:
        if not all((self.section_id, self.version_id, self.location_label, self.text)) or self.ordinal < 0:
            raise ValueError("invalid knowledge section")


@dataclass(frozen=True, slots=True)
class KnowledgeChunk:
    chunk_id: str
    citation_id: str
    project_id: str
    document_id: str
    version_id: str
    version_no: int
    section_id: str
    ordinal: int
    title: str
    location_label: str
    text: str
    text_sha256: str
    token_count: int
    previous_chunk_id: str | None = None
    next_chunk_id: str | None = None

    @property
    def embedding_text(self) -> str:
        return f"{self.title[:240]}\n{self.text}"

    def __post_init__(self) -> None:
        if not all((self.chunk_id, self.citation_id, self.project_id, self.document_id, self.version_id, self.section_id, self.text)):
            raise ValueError("invalid knowledge chunk")
        if not self.citation_id.startswith("kc_") or len(self.text_sha256) != 64:
            raise ValueError("invalid knowledge chunk identity")
        if self.ordinal < 0 or self.version_no < 1 or self.token_count < 0:
            raise ValueError("invalid knowledge chunk ordering")


@dataclass(frozen=True, slots=True)
class KnowledgeDocument:
    document_id: str
    project_id: str
    title: str
    media_type: str
    status: KnowledgeDocumentStatus
    active_version_id: str | None
    created_at: datetime
    updated_at: datetime
    chunk_count: int = 0
    active_version_no: int | None = None
    last_error_code: str | None = None


@dataclass(frozen=True, slots=True)
class KnowledgeVersion:
    version_id: str
    document_id: str
    version_no: int
    source_sha256: str
    text_sha256: str
    parser_id: str
    parser_version: str
    chunk_profile_id: str
    embedding_profile_id: str
    state: KnowledgeVersionState
    created_at: datetime


@dataclass(frozen=True, slots=True)
class KnowledgeImportJob:
    job_id: str
    project_id: str
    document_id: str
    version_id: str
    stage: KnowledgeJobStage
    status: KnowledgeJobStatus
    progress: int
    attempts: int
    error_code: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class KnowledgeIndexGeneration:
    generation_id: str
    project_id: str
    state: KnowledgeGenerationState
    path_key: str
    chunk_count: int
    vector_dimension: int | None
    embedding_profile_id: str
    created_at: datetime
    published_at: datetime | None


@dataclass(frozen=True, slots=True)
class SourcePreflight:
    attachment_id: str
    display_name: str
    media_type: str
    byte_count: int
    source_sha256: str
    duplicate_document_id: str | None = None
    parser_id: str | None = None


@dataclass(frozen=True, slots=True)
class ExtractedKnowledgeSource:
    snapshot: KnowledgeSourceSnapshot
    parser_id: str
    parser_version: str
    sections: tuple[tuple[str, str, str], ...]
    text_sha256: str


@dataclass(frozen=True, slots=True)
class SemanticCandidate:
    chunk_id: str
    score: float


@dataclass(frozen=True, slots=True)
class SemanticBuildResult:
    generation_id: str
    path_key: str
    chunk_count: int
    dimension: int
    embedding_profile_id: str = ""
    embedding_cache_hits: int = 0
    embedding_cache_misses: int = 0


@dataclass(frozen=True, slots=True)
class KnowledgeHit:
    citation_id: str
    citation: str
    title: str
    version: int
    location: str
    snippet: str
    match_reasons: tuple[Literal["keyword", "semantic"], ...]
    score: float


@dataclass(frozen=True, slots=True)
class KnowledgeReadResult:
    citation: str
    title: str
    version: int
    location: str
    content: str
    source_media_type: str
