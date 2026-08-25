"""Application boundary for Memory facts, candidates and retrieval."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import json
from typing import Any

from fleetops.application.ports.memory import (
    CandidateUpdate, MemoryCandidateInput, MemoryProjectSettings, MemoryRevisionInput,
    MemoryActivityJournal, MemorySearchPort, MemorySourceResolver,
)
from fleetops.domain.memory import (
    MemoryCandidate,
    MemoryActivity,
    MemoryCandidateStatus,
    MemoryKind,
    MemoryRecord,
    MemoryRevision,
    MemoryScope,
    MemorySearchResult,
    MemorySourceRef,
    content_digest,
)
from fleetops.domain.project import ProjectAccessContext
from fleetops.application.ports.memory import (
    MemoryCandidateResolvedError,
    MemoryNotFoundError,
    MemoryRepositoryError,
    MemoryRevisionConflictError,
    MemoryScopeDeniedError, MemorySourceDeniedError, MemoryRepository,
)


class MemoryServiceError(RuntimeError):
    def __init__(self, code: str, safe_message: str) -> None:
        super().__init__(safe_message)
        self.code = code
        self.safe_message = safe_message


@dataclass(frozen=True, slots=True)
class MemorySettings:
    enabled: bool = True
    review_enabled: bool = True
    review_turn_interval: int = 5
    review_model_id: str = "default"
    review_input_tokens: int = 4_000
    review_output_tokens: int = 1_200
    review_timeout_seconds: float = 8.0
    recall_mode: str = "hybrid"
    hint_deadline_ms: int = 50
    hint_max_items: int = 3
    hint_max_bytes: int = 1536
    semantic_max_items: int = 5
    semantic_turn_bytes: int = 20 * 1024
    semantic_manifest_max_items: int = 200
    semantic_input_max_bytes: int = 20 * 1024
    semantic_item_max_bytes: int = 2_048
    semantic_output_tokens: int = 500
    semantic_timeout_ms: int = 1_500

    def __post_init__(self) -> None:
        if self.review_turn_interval < 1 or self.recall_mode not in {"deterministic", "hybrid"}:
            raise ValueError("invalid memory settings")
        if (
            not self.review_model_id.strip()
            or not 256 <= self.review_input_tokens <= 20_000
            or not 64 <= self.review_output_tokens <= 4_000
            or not 0 < self.review_timeout_seconds <= 60
        ):
            raise ValueError("invalid memory review limits")
        if not 1 <= self.hint_max_items <= 8 or self.hint_deadline_ms < 1 or self.hint_max_bytes < 1:
            raise ValueError("invalid memory hint limits")
        if not 1 <= self.semantic_max_items <= 5 or self.semantic_turn_bytes < 1:
            raise ValueError("invalid semantic limits")
        if not 1 <= self.semantic_manifest_max_items <= 200 or self.semantic_input_max_bytes < 1:
            raise ValueError("invalid semantic manifest limits")
        if self.semantic_item_max_bytes < 256 or self.semantic_output_tokens < 1 or self.semantic_timeout_ms < 1:
            raise ValueError("invalid semantic selector limits")


class MemoryService:
    def __init__(
        self, repository: MemoryRepository, *, settings: MemorySettings = MemorySettings(),
        source_resolver: MemorySourceResolver | None = None,
        activity_journal: MemoryActivityJournal | None = None,
    ) -> None:
        self._repository = repository
        self.settings = settings
        self._source_resolver = source_resolver
        self._activity_journal = activity_journal
        self._search_provider: MemorySearchPort | None = None
        self._review_scheduler: Any | None = None

    def configure_review_scheduler(self, scheduler: Any) -> None:
        self._review_scheduler = scheduler

    def configure_search_provider(self, provider: MemorySearchPort) -> None:
        self._search_provider = provider

    async def initialize(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def is_enabled(self, access: ProjectAccessContext) -> bool:
        return self.settings.enabled and (await self._repository.get_project_settings(access)).enabled

    async def project_settings(self, access: ProjectAccessContext) -> MemoryProjectSettings:
        settings = await self._repository.get_project_settings(access)
        return MemoryProjectSettings(
            enabled=self.settings.enabled and settings.enabled,
            revision=settings.revision,
        )

    async def set_project_enabled(
        self, access: ProjectAccessContext, *, enabled: bool, expected_revision: int
    ) -> MemoryProjectSettings:
        if enabled and not self.settings.enabled:
            raise MemoryServiceError("memory_disabled", "Memory is disabled for this project or session.")
        try:
            return await self._repository.set_project_enabled(
                access, enabled=enabled, expected_revision=expected_revision
            )
        except MemoryRepositoryError as exc:
            raise self._map_error(exc) from exc

    async def _enabled(self, access: ProjectAccessContext) -> None:
        if not await self.is_enabled(access):
            raise MemoryServiceError("memory_disabled", "Memory is disabled for this project or session.")

    async def propose(
        self, access: ProjectAccessContext, *, kind: MemoryKind, title: str, content: str,
        applicable_conditions: str = "", source_ids: tuple[str, ...],
        suggested_scope: MemoryScope = MemoryScope.PROJECT, proposed_by: str = "agent", reason: str = "",
    ) -> MemoryCandidate:
        await self._enabled(access)
        if suggested_scope is MemoryScope.PROJECT and not access.project_id:
            raise MemoryServiceError("memory_scope_denied", "Project memory requires an active project.")
        try:
            if self._source_resolver is None:
                raise MemorySourceDeniedError("memory source resolver is unavailable")
            sources = await self._source_resolver.resolve_sources(access, source_ids)
            self._verified_fact_citations(kind, sources)
            return await self._repository.create_candidate(
                access,
                MemoryCandidateInput(kind=kind, title=title, content=content, applicable_conditions=applicable_conditions, sources=sources, suggested_scope=suggested_scope, reason=reason),
                proposed_by=proposed_by,
            )
        except MemoryRepositoryError as exc:
            raise self._map_error(exc) from exc

    async def propose_from_review_window(
        self, access: ProjectAccessContext, *, kind: MemoryKind, title: str, content: str,
        applicable_conditions: str, sources: tuple[MemorySourceRef, ...],
        suggested_scope: MemoryScope, reason: str,
    ) -> MemoryCandidate:
        """Internal-only path for a Host-created review window with prevalidated sources."""

        await self._enabled(access)
        if not sources:
            raise MemoryServiceError("memory_source_denied", "Memory requires an authorized source.")
        try:
            self._verified_fact_citations(kind, sources)
            return await self._repository.create_candidate(
                access,
                MemoryCandidateInput(
                    kind=kind, title=title, content=content,
                    applicable_conditions=applicable_conditions, sources=sources,
                    suggested_scope=suggested_scope, reason=reason,
                ),
                proposed_by="background_review",
            )
        except MemoryRepositoryError as exc:
            raise self._map_error(exc) from exc

    async def list_candidates(self, access: ProjectAccessContext, *, statuses: tuple[MemoryCandidateStatus, ...] = ()) -> tuple[MemoryCandidate, ...]:
        await self._enabled(access)
        return await self._repository.list_candidates(access, statuses)

    async def list_actor_overview(
        self, actor_id: str
    ) -> tuple[tuple[MemoryRecord, ...], tuple[MemoryCandidate, ...]]:
        """Return only the authenticated actor's durable memory management view."""

        if not actor_id.strip():
            raise MemoryServiceError("memory_scope_denied", "Memory scope is unavailable.")
        try:
            records, candidates = await asyncio.gather(
                self._repository.list_actor_records(actor_id),
                self._repository.list_actor_candidates(actor_id),
            )
            return records, candidates
        except MemoryRepositoryError as exc:
            raise self._map_error(exc) from exc

    async def candidate_origin(self, actor_id: str, candidate_id: str) -> tuple[str, str] | None:
        if not actor_id.strip() or not candidate_id.strip():
            raise MemoryServiceError("memory_scope_denied", "Memory scope is unavailable.")
        try:
            return await self._repository.candidate_origin(actor_id, candidate_id)
        except MemoryRepositoryError as exc:
            raise self._map_error(exc) from exc

    async def get_candidate(self, access: ProjectAccessContext, candidate_id: str) -> MemoryCandidate:
        await self._enabled(access)
        candidate = await self._repository.get_candidate(access, candidate_id)
        if candidate is None:
            raise MemoryServiceError("memory_not_found", "Memory candidate was not found.")
        return candidate

    async def update_candidate(self, access: ProjectAccessContext, candidate_id: str, update: CandidateUpdate) -> MemoryCandidate:
        await self._enabled(access)
        try:
            return await self._repository.update_candidate(access, candidate_id, update)
        except MemoryRepositoryError as exc:
            raise self._map_error(exc) from exc

    async def confirm(self, access: ProjectAccessContext, candidate_id: str, *, expected_revision: int, content_hash: str, scope: MemoryScope) -> tuple[MemoryRecord, MemoryRevision]:
        await self._enabled(access)
        try:
            candidate = await self._repository.get_candidate(access, candidate_id)
            if candidate is None:
                raise MemoryNotFoundError("memory candidate was not found")
            verified_fact_citations = await self._reauthorize_candidate_sources(
                access, candidate.kind, candidate.sources,
            )
            return await self._repository.confirm_candidate(
                access, candidate_id, expected_revision=expected_revision,
                content_hash=content_hash, scope=scope,
                verified_fact_citations=verified_fact_citations,
            )
        except MemoryRepositoryError as exc:
            raise self._map_error(exc) from exc

    async def _reauthorize_candidate_sources(
        self, access: ProjectAccessContext, kind: MemoryKind,
        sources: tuple[MemorySourceRef, ...],
    ) -> tuple[str, ...]:
        """Recheck live Host evidence before a candidate becomes a fact.

        Imported bundles remain unavailable provenance. A cross-project copy or
        migration instead carries an origin revision that was read under the
        source access context and must still be an active same-actor revision.
        """

        live = tuple(
            source for source in sources
            if source.source_kind in {"session_message", "verification_fact"}
        )
        refreshed_by_citation: dict[str, MemorySourceRef] = {}
        if live:
            if self._source_resolver is None:
                raise MemorySourceDeniedError("memory source resolver is unavailable")
            resolved = await self._source_resolver.resolve_sources(
                access, tuple(source.citation for source in live),
            )
            refreshed_by_citation = {source.citation: source for source in resolved}
            for source in live:
                refreshed = refreshed_by_citation.get(source.citation)
                if refreshed is None or refreshed.source_kind != source.source_kind or (
                    source.content_hash and refreshed.content_hash != source.content_hash
                ):
                    raise MemorySourceDeniedError("memory source is no longer authorized")
        for source in sources:
            if source.source_kind not in {"memory_copy", "memory_migration"}:
                continue
            if not source.available or not await self._repository.origin_reference_is_active(
                access, source.citation, source.content_hash,
            ):
                raise MemorySourceDeniedError("memory origin is no longer authorized")
        return self._verified_fact_citations(
            kind,
            tuple(
                refreshed_by_citation[source.citation]
                for source in live if source.source_kind == "verification_fact"
            ),
        )

    @staticmethod
    def _verified_fact_citations(
        kind: MemoryKind, sources: tuple[MemorySourceRef, ...]
    ) -> tuple[str, ...]:
        if kind is not MemoryKind.VERIFIED_EXPERIENCE:
            return ()
        citations = tuple(
            source.citation for source in sources
            if source.source_kind == "verification_fact" and source.available
        )
        if not citations:
            raise MemorySourceDeniedError(
                "verified experience requires a passed verification fact"
            )
        return citations

    async def idempotency_response(
        self, access: ProjectAccessContext, *, operation: str, key: str
    ) -> dict[str, object] | None:
        value = await self._repository.get_idempotency(access, operation=operation, key=key)
        return json.loads(value) if value is not None else None

    async def save_idempotency_response(
        self, access: ProjectAccessContext, *, operation: str, key: str, value: dict[str, object]
    ) -> None:
        await self._repository.save_idempotency(
            access, operation=operation, key=key,
            response_json=json.dumps(value, ensure_ascii=False, separators=(",", ":")),
        )

    async def reject(self, access: ProjectAccessContext, candidate_id: str, *, reason: str = "user_rejected") -> MemoryCandidate:
        await self._enabled(access)
        try:
            return await self._repository.reject_candidate(access, candidate_id, reason=reason)
        except MemoryRepositoryError as exc:
            raise self._map_error(exc) from exc

    async def list_records(self, access: ProjectAccessContext) -> tuple[MemoryRecord, ...]:
        await self._enabled(access)
        return await self._repository.list_records(access)

    async def get_record(self, access: ProjectAccessContext, memory_id: str) -> MemoryRecord:
        await self._enabled(access)
        record = await self._repository.get_record(access, memory_id)
        if record is None:
            raise MemoryServiceError("memory_not_found", "Memory record was not found.")
        return record

    async def read(self, access: ProjectAccessContext, memory_id: str) -> MemoryRevision:
        await self._enabled(access)
        revision = await self._repository.get_active_revision(access, memory_id)
        if revision is None:
            raise MemoryServiceError("memory_not_found", "Memory record was not found.")
        await self._repository.record_used(access, memory_id)
        return revision

    async def search(self, access: ProjectAccessContext, query: str, *, limit: int = 5) -> tuple[MemorySearchResult, ...]:
        await self._enabled(access)
        if len(query.encode("utf-8")) > 512:
            query = query[:512]
        if self._search_provider is None:
            return ()
        return await self._search_provider.search(
            access, query, limit=min(max(limit, 1), self.settings.semantic_manifest_max_items),
        )

    async def retire(self, access: ProjectAccessContext, memory_id: str) -> MemoryRecord:
        await self._enabled(access)
        try:
            return await self._repository.retire(access, memory_id)
        except MemoryRepositoryError as exc:
            raise self._map_error(exc) from exc

    async def purge(self, access: ProjectAccessContext, memory_id: str) -> None:
        await self._enabled(access)
        try:
            await self._repository.purge(access, memory_id)
        except MemoryRepositoryError as exc:
            raise self._map_error(exc) from exc

    async def revise(
        self, access: ProjectAccessContext, memory_id: str, value: MemoryRevisionInput
    ) -> tuple[MemoryRecord, MemoryRevision]:
        await self._enabled(access)
        try:
            return await self._repository.revise_record(access, memory_id, value)
        except MemoryRepositoryError as exc:
            raise self._map_error(exc) from exc

    async def copy_to_project(
        self, source_access: ProjectAccessContext, target_access: ProjectAccessContext,
        memory_id: str, *, target_scope: MemoryScope,
    ) -> MemoryCandidate:
        await self._enabled(source_access)
        if source_access.actor_id != target_access.actor_id:
            raise MemoryServiceError("memory_scope_denied", "Memory scope is not available in this project.")
        revision = await self.read(source_access, memory_id)
        if revision.kind is MemoryKind.VERIFIED_EXPERIENCE:
            raise MemoryServiceError(
                "memory_source_denied",
                "Verified experience cannot be copied without a passed verification fact in this session.",
            )
        # Do not replay historical raw source references into a different
        # scope. The source-side confirmed revision is rechecked on confirmation.
        sources = (MemorySourceRef(
            source_kind="memory_copy", citation=revision.revision_id,
            content_hash=revision.content_hash,
            available=True,
        ),)
        await self._enabled(target_access)
        try:
            return await self._repository.create_candidate(
                target_access,
                MemoryCandidateInput(
                    kind=revision.kind, title=revision.title, content=revision.content,
                    applicable_conditions=revision.applicable_conditions, sources=sources,
                    suggested_scope=target_scope,
                    reason="Copied from an existing memory; confirmation is required.",
                ),
                proposed_by="user_copy",
            )
        except MemoryRepositoryError as exc:
            raise self._map_error(exc) from exc

    async def migrate_to_project(
        self, source_access: ProjectAccessContext, target_access: ProjectAccessContext,
        memory_id: str, *, target_scope: MemoryScope,
    ) -> MemoryCandidate:
        """Create a user-confirmed migration; source retires only after confirmation."""

        await self._enabled(source_access)
        await self._enabled(target_access)
        if source_access.actor_id != target_access.actor_id:
            raise MemoryServiceError("memory_scope_denied", "Memory scope is not available in this project.")
        revision = await self.read(source_access, memory_id)
        if revision.kind is MemoryKind.VERIFIED_EXPERIENCE:
            raise MemoryServiceError(
                "memory_source_denied",
                "Verified experience cannot be migrated without a passed verification fact in this session.",
            )
        try:
            return await self._repository.create_candidate(
                target_access,
                MemoryCandidateInput(
                    kind=revision.kind, title=revision.title, content=revision.content,
                    applicable_conditions=revision.applicable_conditions,
                    sources=(MemorySourceRef(
                        "memory_migration", revision.revision_id,
                        content_hash=revision.content_hash,
                        available=True,
                    ),),
                    suggested_scope=target_scope,
                    reason="Migration proposal; the source retires only after confirmation.",
                ),
                proposed_by="user_migrate",
            )
        except MemoryRepositoryError as exc:
            raise self._map_error(exc) from exc

    async def export_records(self, access: ProjectAccessContext) -> tuple[dict[str, object], ...]:
        await self._enabled(access)
        values = await self.list_records(access)
        exported: list[dict[str, object]] = []
        for record in values:
            revision = await self.read(access, record.memory_id)
            exported.append({
                "schema_version": 2, "memory_id": record.memory_id,
                "active_revision_id": revision.revision_id, "kind": revision.kind.value, "title": revision.title,
                "content": revision.content, "applicable_conditions": revision.applicable_conditions,
                "scope": record.scope.value,
                "sources": [
                    {"source_kind": source.source_kind, "citation": source.citation,
                     "content_hash": source.content_hash, "version": source.version,
                     "available": source.available}
                    for source in revision.sources
                ],
            })
        return tuple(exported)

    async def import_as_candidates(
        self, access: ProjectAccessContext, values: tuple[dict[str, object], ...]
    ) -> tuple[MemoryCandidate, ...]:
        await self._enabled(access)
        if len(values) > 100:
            raise MemoryServiceError("memory_storage_unavailable", "Memory import is too large.")
        candidates: list[MemoryCandidate] = []
        for item in values:
            try:
                origin_memory_id = str(item.get("memory_id") or "")
                if origin_memory_id and await self._repository.is_tombstoned(access, origin_memory_id):
                    raise MemoryServiceError("memory_tombstoned", "A purged memory cannot be restored from an import.")
                kind = MemoryKind(str(item["kind"]))
                title = str(item["title"])
                content = str(item["content"])
                applicable_conditions = str(item.get("applicable_conditions") or "")
                imported_hash = content_digest(
                    title=title, content=content,
                    conditions=applicable_conditions, kind=kind,
                )
                if await self._repository.is_tombstoned_content(access, imported_hash):
                    raise MemoryServiceError("memory_tombstoned", "A purged memory cannot be restored from an import.")
                # Imports are user-authorized bundles, not a replay of historical
                # session/file authority.  Preserve provenance as unavailable evidence
                # so no old source ID is granted authority in the new Host session.
                imported_sources = item.get("sources", ())
                if not isinstance(imported_sources, (list, tuple)) or not imported_sources:
                    raise ValueError("imported memory has no source provenance")
                bundle = json.dumps(imported_sources, ensure_ascii=True, sort_keys=True)
                source_id = str(item.get("active_revision_id") or origin_memory_id or hashlib.sha256(bundle.encode()).hexdigest())
                sources = (MemorySourceRef(
                    source_kind="import_bundle",
                    citation=f"import:{source_id}",
                    content_hash=hashlib.sha256(bundle.encode()).hexdigest(),
                    available=False,
                ),)
                candidate = await self.propose_from_review_window(
                    access, kind=kind, title=title, content=content,
                    applicable_conditions=applicable_conditions,
                    sources=sources, suggested_scope=MemoryScope(str(item.get("scope") or "project")),
                    reason="Imported memory requires confirmation.",
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise MemoryServiceError("memory_storage_unavailable", "Memory import contains an invalid record.") from exc
            candidates.append(candidate)
        return tuple(candidates)

    async def request_review(
        self, access: ProjectAccessContext, *, focus: str = ""
    ) -> object:
        await self._enabled(access)
        if not self.settings.review_enabled or self._review_scheduler is None:
            raise MemoryServiceError("memory_review_unavailable", "Memory review is not available.")
        from fleetops.application.services.memory_review_scheduler import ReviewTrigger
        job = await self._review_scheduler.enqueue(
            access, window_end=("manual:" + focus[:512]), trigger=ReviewTrigger.MANUAL,
        )
        if job is None:
            raise MemoryServiceError("memory_review_unavailable", "Memory review is not available.")
        return job

    async def review_jobs(self, access: ProjectAccessContext) -> tuple[object, ...]:
        await self._enabled(access)
        if self._review_scheduler is None:
            return ()
        return await self._review_scheduler.history(access.session_id)

    async def activity(self, access: ProjectAccessContext) -> tuple[MemoryActivity, ...]:
        await self._enabled(access)
        if self._activity_journal is None:
            return ()
        return await self._activity_journal.list_activities(access.session_id)

    @staticmethod
    def _map_error(exc: MemoryRepositoryError) -> MemoryServiceError:
        return MemoryServiceError(exc.code, {
            "memory_not_found": "Memory record was not found.",
            "memory_revision_conflict": "Memory changed; refresh and try again.",
            "memory_candidate_resolved": "Memory candidate is already resolved.",
            "memory_scope_denied": "Memory scope is not available in this project.",
            "memory_source_denied": "Memory requires an authorized source from this session.",
            "memory_tombstoned": "A purged memory cannot be restored from an import.",
        }.get(exc.code, "Memory storage is temporarily unavailable."))
