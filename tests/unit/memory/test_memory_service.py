from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from fleetops.application.ports.memory import MemoryCandidateInput
from fleetops.application.services.memory_service import MemoryService, MemoryServiceError
from fleetops.application.services.verification_service import (
    VerificationDisposition,
    VerificationFact,
)
from fleetops.domain.memory import MemoryKind, MemoryScope, MemorySourceRef
from fleetops.domain.project import ProjectAccessContext
from fleetops.infrastructure.memory.storage import MemoryStorage
from fleetops.infrastructure.session.memory_review_source import SessionMemoryReviewSource


class _MutableSourceResolver:
    def __init__(self) -> None:
        self.content = "original evidence"

    async def resolve_sources(self, _access, source_ids: tuple[str, ...]) -> tuple[MemorySourceRef, ...]:
        import hashlib
        return tuple(MemorySourceRef(
            "session_message", source_id,
            content_hash=hashlib.sha256(self.content.encode()).hexdigest(),
        ) for source_id in source_ids)


class _VerificationSessions:
    def __init__(self, fact: VerificationFact | None) -> None:
        self.fact = fact

    async def list_messages(self, _session_id: str):
        return (
            SimpleNamespace(
                message_id="m1", content="The deployment completed.",
                kind=SimpleNamespace(value="text"),
            ),
        )

    async def list_verification_facts(self, _session_id: str):
        return () if self.fact is None else (self.fact,)


def _verification_fact(disposition: VerificationDisposition) -> VerificationFact:
    return VerificationFact(
        fact_id="fact-1", contract_id="deployment-health", prepared_action_id="action-1",
        prepared_action_hash="a" * 64, source_call_id="call-1", disposition=disposition,
        observed_at=datetime.now(timezone.utc), evidence_refs=(), safe_summary="Deployment health check.",
    )


def access(tmp_path: Path) -> ProjectAccessContext:
    return ProjectAccessContext("actor-a", "project-a", "session-a", "env", str(tmp_path.resolve()), 1)


@pytest.mark.asyncio
async def test_import_uses_inert_bundle_provenance_and_blocks_tombstones(tmp_path: Path) -> None:
    storage = MemoryStorage(tmp_path / "memory")
    await storage.initialize()
    service = MemoryService(storage.repository)
    current = access(tmp_path)
    imported = {
        "memory_id": "external-memory-1",
        "active_revision_id": "external-revision-1",
        "kind": MemoryKind.PROJECT_CONTEXT.value,
        "title": "Imported context",
        "content": "Use the managed queue.",
        "scope": MemoryScope.PROJECT.value,
        "sources": [{"source_kind": "session_message", "citation": "msg-secret", "available": True}],
    }

    candidate = (await service.import_as_candidates(current, (imported,)))[0]
    assert candidate.sources[0].source_kind == "import_bundle"
    assert candidate.sources[0].citation == "import:external-revision-1"
    assert candidate.sources[0].available is False

    original = await storage.repository.create_candidate(
        current,
        MemoryCandidateInput(
            MemoryKind.PROJECT_CONTEXT, "Purge me", "Do not restore this.",
            sources=(MemorySourceRef("session_message", "message-1"),),
        ),
        proposed_by="user",
    )
    record, _ = await storage.repository.confirm_candidate(
        current, original.candidate_id, expected_revision=1,
        content_hash=original.content_hash, scope=MemoryScope.PROJECT,
    )
    exported = (await service.export_records(current))[0]
    await service.purge(current, record.memory_id)

    with pytest.raises(MemoryServiceError, match="purged memory"):
        await service.import_as_candidates(current, (exported,))
    exported_without_id = {key: value for key, value in exported.items() if key != "memory_id"}
    with pytest.raises(MemoryServiceError, match="purged memory"):
        await service.import_as_candidates(current, (exported_without_id,))


@pytest.mark.asyncio
async def test_confirmation_reauthorizes_live_candidate_sources(tmp_path: Path) -> None:
    storage = MemoryStorage(tmp_path / "memory")
    await storage.initialize()
    resolver = _MutableSourceResolver()
    service = MemoryService(storage.repository, source_resolver=resolver)
    current = access(tmp_path)
    candidate = await service.propose(
        current, kind=MemoryKind.PROJECT_CONTEXT, title="Queue decision",
        content="Use the durable queue.", source_ids=("session-message-1",),
    )
    resolver.content = "edited evidence"

    with pytest.raises(MemoryServiceError) as error:
        await service.confirm(
            current, candidate.candidate_id, expected_revision=candidate.revision,
            content_hash=candidate.content_hash, scope=MemoryScope.PROJECT,
        )

    assert error.value.code == "memory_source_denied"


@pytest.mark.asyncio
async def test_verified_experience_requires_a_live_passed_verification_fact(tmp_path: Path) -> None:
    storage = MemoryStorage(tmp_path / "memory")
    await storage.initialize()
    sessions = _VerificationSessions(_verification_fact(VerificationDisposition.PASSED))
    service = MemoryService(
        storage.repository, source_resolver=SessionMemoryReviewSource(sessions),
    )
    current = access(tmp_path)
    kwargs = {
        "kind": MemoryKind.VERIFIED_EXPERIENCE,
        "title": "Deployment verification",
        "content": "The deployment passed its health verification.",
        "source_ids": ("session-message:m1",),
    }

    with pytest.raises(MemoryServiceError) as ordinary_message:
        await service.propose(current, **kwargs)
    assert ordinary_message.value.code == "memory_source_denied"

    sessions.fact = _verification_fact(VerificationDisposition.FAILED)
    with pytest.raises(MemoryServiceError) as failed_fact:
        await service.propose(
            current, **(kwargs | {"source_ids": ("verification-fact:fact-1",)})
        )
    assert failed_fact.value.code == "memory_source_denied"

    sessions.fact = _verification_fact(VerificationDisposition.PASSED)
    candidate = await service.propose(
        current, **(kwargs | {"source_ids": ("verification-fact:fact-1",)})
    )
    record, revision = await service.confirm(
        current, candidate.candidate_id, expected_revision=candidate.revision,
        content_hash=candidate.content_hash, scope=MemoryScope.PROJECT,
    )
    assert record.kind is MemoryKind.VERIFIED_EXPERIENCE
    assert revision.sources[0].source_kind == "verification_fact"

    expiring = await service.propose(
        current,
        **(kwargs | {
            "title": "Deployment verification follow-up",
            "content": "A separate deployment passed its health verification.",
            "source_ids": ("verification-fact:fact-1",),
        }),
    )
    sessions.fact = None
    with pytest.raises(MemoryServiceError) as missing_fact:
        await service.confirm(
            current, expiring.candidate_id, expected_revision=expiring.revision,
            content_hash=expiring.content_hash, scope=MemoryScope.PROJECT,
        )
    assert missing_fact.value.code == "memory_source_denied"

    with pytest.raises(MemoryServiceError) as review_bypass:
        await service.propose_from_review_window(
            current, kind=MemoryKind.VERIFIED_EXPERIENCE,
            title="Review extraction", content="A deployment passed.",
            applicable_conditions="", sources=(MemorySourceRef("session_message", "session-message:m1"),),
            suggested_scope=MemoryScope.PROJECT, reason="review",
        )
    assert review_bypass.value.code == "memory_source_denied"


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ("copy", "migrate"))
async def test_cross_project_confirmation_rechecks_the_authorized_origin_revision(
    tmp_path: Path, operation: str,
) -> None:
    storage = MemoryStorage(tmp_path / "memory")
    await storage.initialize()
    service = MemoryService(storage.repository)
    source = access(tmp_path)
    target = ProjectAccessContext(
        "actor-a", "project-b", "session-b", "env", str(tmp_path.resolve()), 1,
    )
    original = await storage.repository.create_candidate(
        source,
        MemoryCandidateInput(
            MemoryKind.PROJECT_CONTEXT, "Origin", "Keep queue decisions durable.",
            sources=(MemorySourceRef("session_message", "session-message-1"),),
        ),
        proposed_by="user",
    )
    record, _ = await storage.repository.confirm_candidate(
        source, original.candidate_id, expected_revision=1,
        content_hash=original.content_hash, scope=MemoryScope.PROJECT,
    )
    propose = (
        service.copy_to_project if operation == "copy" else service.migrate_to_project
    )
    candidate = await propose(
        source, target, record.memory_id, target_scope=MemoryScope.PROJECT,
    )
    assert candidate.sources[0].available is True
    await service.purge(source, record.memory_id)

    with pytest.raises(MemoryServiceError) as error:
        await service.confirm(
            target, candidate.candidate_id, expected_revision=candidate.revision,
            content_hash=candidate.content_hash, scope=MemoryScope.PROJECT,
        )

    assert error.value.code == "memory_source_denied"


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ("copy", "migrate"))
async def test_verified_experience_cannot_create_an_unverifiable_cross_project_candidate(
    tmp_path: Path, operation: str,
) -> None:
    storage = MemoryStorage(tmp_path / "memory")
    await storage.initialize()
    service = MemoryService(storage.repository)
    source = access(tmp_path)
    target = ProjectAccessContext(
        "actor-a", "project-b", "session-b", "env", str(tmp_path.resolve()), 1,
    )
    candidate = await storage.repository.create_candidate(
        source,
        MemoryCandidateInput(
            MemoryKind.VERIFIED_EXPERIENCE, "Verified deployment",
            "The deployment passed its health verification.",
            sources=(MemorySourceRef("verification_fact", "verification-fact:fact-1"),),
        ),
        proposed_by="user",
    )
    record, _ = await storage.repository.confirm_candidate(
        source, candidate.candidate_id, expected_revision=candidate.revision,
        content_hash=candidate.content_hash, scope=MemoryScope.PROJECT,
        verified_fact_citations=("verification-fact:fact-1",),
    )
    transfer = service.copy_to_project if operation == "copy" else service.migrate_to_project

    with pytest.raises(MemoryServiceError) as error:
        await transfer(source, target, record.memory_id, target_scope=MemoryScope.PROJECT)

    assert error.value.code == "memory_source_denied"
