"""Narrow application ports for the Memory plugin."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from fleetops.domain.memory import (
    MemoryCandidate,
    MemoryCandidateStatus,
    MemoryActivity,
    MemoryHint,
    MemoryKind,
    MemoryRecord,
    MemoryRevision,
    MemoryScope,
    MemorySearchResult,
    MemorySourceRef,
)
from fleetops.domain.project import ProjectAccessContext


class MemoryRepositoryError(RuntimeError):
    code = "memory_storage_unavailable"


class MemoryNotFoundError(MemoryRepositoryError):
    code = "memory_not_found"


class MemoryRevisionConflictError(MemoryRepositoryError):
    code = "memory_revision_conflict"


class MemoryScopeDeniedError(MemoryRepositoryError):
    code = "memory_scope_denied"


class MemoryCandidateResolvedError(MemoryRepositoryError):
    code = "memory_candidate_resolved"


class MemorySourceDeniedError(MemoryRepositoryError):
    code = "memory_source_denied"


@dataclass(frozen=True, slots=True)
class MemoryCandidateInput:
    kind: MemoryKind
    title: str
    content: str
    applicable_conditions: str = ""
    sources: tuple[MemorySourceRef, ...] = ()
    suggested_scope: MemoryScope = MemoryScope.PROJECT
    reason: str = ""


@dataclass(frozen=True, slots=True)
class CandidateUpdate:
    expected_revision: int
    content_hash: str
    title: str
    content: str
    applicable_conditions: str
    suggested_scope: MemoryScope
    reason: str = ""


@dataclass(frozen=True, slots=True)
class MemoryRevisionInput:
    expected_active_revision: int
    title: str
    content: str
    applicable_conditions: str
    kind: MemoryKind

    def __post_init__(self) -> None:
        if self.expected_active_revision < 1:
            raise ValueError("expected active revision must be positive")


@dataclass(frozen=True, slots=True)
class MemoryProjectSettings:
    enabled: bool
    revision: int

    def __post_init__(self) -> None:
        if self.revision < 0:
            raise ValueError("memory project settings revision must not be negative")


class MemoryRepository(Protocol):
    async def get_project_settings(
        self, access: ProjectAccessContext
    ) -> MemoryProjectSettings: ...

    async def set_project_enabled(
        self, access: ProjectAccessContext, *, enabled: bool, expected_revision: int
    ) -> MemoryProjectSettings: ...

    async def create_candidate(
        self, access: ProjectAccessContext, value: MemoryCandidateInput, *, proposed_by: str
    ) -> MemoryCandidate: ...

    async def get_candidate(
        self, access: ProjectAccessContext, candidate_id: str
    ) -> MemoryCandidate | None: ...

    async def list_candidates(
        self, access: ProjectAccessContext, statuses: tuple[MemoryCandidateStatus, ...] = ()
    ) -> tuple[MemoryCandidate, ...]: ...

    async def list_actor_candidates(
        self, actor_id: str
    ) -> tuple[MemoryCandidate, ...]: ...

    async def candidate_origin(
        self, actor_id: str, candidate_id: str
    ) -> tuple[str, str] | None: ...

    async def update_candidate(
        self, access: ProjectAccessContext, candidate_id: str, update: CandidateUpdate
    ) -> MemoryCandidate: ...

    async def confirm_candidate(
        self,
        access: ProjectAccessContext,
        candidate_id: str,
        *,
        expected_revision: int,
        content_hash: str,
        scope: MemoryScope,
        verified_fact_citations: tuple[str, ...] = (),
    ) -> tuple[MemoryRecord, MemoryRevision]: ...

    async def reject_candidate(
        self, access: ProjectAccessContext, candidate_id: str, *, reason: str
    ) -> MemoryCandidate: ...

    async def list_records(self, access: ProjectAccessContext) -> tuple[MemoryRecord, ...]: ...

    async def list_actor_records(self, actor_id: str) -> tuple[MemoryRecord, ...]: ...

    async def get_record(
        self, access: ProjectAccessContext, memory_id: str
    ) -> MemoryRecord | None: ...

    async def get_active_revision(
        self, access: ProjectAccessContext, memory_id: str
    ) -> MemoryRevision | None: ...

    async def origin_reference_is_active(
        self, access: ProjectAccessContext, revision_id: str, content_hash: str | None,
    ) -> bool: ...

    async def record_used(self, access: ProjectAccessContext, memory_id: str) -> None: ...

    async def retire(self, access: ProjectAccessContext, memory_id: str) -> MemoryRecord: ...

    async def purge(self, access: ProjectAccessContext, memory_id: str) -> None: ...

    async def is_tombstoned(self, access: ProjectAccessContext, memory_id: str) -> bool: ...

    async def is_tombstoned_content(
        self, access: ProjectAccessContext, content_hash: str
    ) -> bool: ...

    async def get_idempotency(
        self, access: ProjectAccessContext, *, operation: str, key: str
    ) -> str | None: ...

    async def save_idempotency(
        self, access: ProjectAccessContext, *, operation: str, key: str, response_json: str
    ) -> None: ...

    async def revise_record(
        self, access: ProjectAccessContext, memory_id: str, value: MemoryRevisionInput
    ) -> tuple[MemoryRecord, MemoryRevision]: ...


class MemoryStoragePort(Protocol):
    async def initialize(self) -> None: ...

    @property
    def repository(self) -> MemoryRepository: ...

    async def close(self) -> None: ...


class MemorySearchPort(Protocol):
    async def search(
        self, access: ProjectAccessContext, query: str, *, limit: int = 5
    ) -> tuple[MemorySearchResult, ...]: ...

    async def search_hints(
        self, access: ProjectAccessContext, query: str, *, limit: int = 3
    ) -> tuple[MemoryHint, ...]: ...

    async def read(
        self, access: ProjectAccessContext, memory_id: str
    ) -> MemorySearchResult | None: ...


class MemoryHintPort(Protocol):
    async def hints(
        self, access: ProjectAccessContext, user_text: str, *, limit: int = 3, max_bytes: int = 1536
    ) -> tuple[MemoryHint, ...]: ...


class MemoryActivityJournal(Protocol):
    async def list_activities(self, session_id: str) -> tuple[MemoryActivity, ...]: ...


class MemorySourceResolver(Protocol):
    """Resolve opaque, Host-authorized source IDs for one project session."""

    async def resolve_sources(
        self, access: ProjectAccessContext, source_ids: tuple[str, ...]
    ) -> tuple[MemorySourceRef, ...]: ...


@dataclass(frozen=True, slots=True)
class MemoryReviewWindow:
    """Bounded, opaque review input supplied by the trusted Session adapter."""

    material: str
    sources: tuple[MemorySourceRef, ...]
    end_cursor: str | None


class MemoryReviewSourcePort(Protocol):
    async def read_window(
        self, *, session_id: str, after_cursor: str | None, window_end: str, max_bytes: int
    ) -> MemoryReviewWindow: ...

    async def resolve_sources(
        self, access: ProjectAccessContext, source_ids: tuple[str, ...]
    ) -> tuple[MemorySourceRef, ...]: ...
