from __future__ import annotations

from pathlib import Path

import pytest

from fleetops.application.ports.memory import MemoryCandidateInput
from fleetops.domain.memory import MemoryKind, MemoryScope, MemorySourceRef
from fleetops.domain.memory import MemoryActivityKind
from fleetops.domain.project import ProjectAccessContext
from fleetops.infrastructure.memory.repository import MemoryRevisionConflictError
from fleetops.application.ports.memory import MemorySourceDeniedError
from fleetops.infrastructure.memory.index_outbox import MemoryIndexOutboxWorker
from fleetops.infrastructure.memory.search_provider import MemorySearchProvider
from fleetops.infrastructure.memory.storage import MemoryStorage
from fleetops.infrastructure.retrieval.index_provider import SQLiteFTS5IndexProvider


def access(tmp_path: Path, *, project: str = "project-a", actor: str = "actor-a") -> ProjectAccessContext:
    return ProjectAccessContext(actor, project, f"session-{project}", "env", str(tmp_path.resolve()), 1)


async def search_stack(tmp_path: Path, storage: MemoryStorage):
    index = SQLiteFTS5IndexProvider(tmp_path / "retrieval.sqlite", namespace="memory")
    await index.initialize()
    return MemoryIndexOutboxWorker(storage.repository, index), MemorySearchProvider(storage.repository, index), index


@pytest.mark.asyncio
async def test_confirmation_is_required_and_scope_isolated(tmp_path: Path) -> None:
    storage = MemoryStorage(tmp_path / "app-data" / "plugins" / "memory")
    await storage.initialize()
    repo = storage.repository
    outbox, search, _ = await search_stack(tmp_path, storage)
    first = access(tmp_path)
    candidate = await repo.create_candidate(
        first,
        MemoryCandidateInput(
            MemoryKind.PROJECT_CONTEXT,
            "Project decision",
            "Use SQLite as the fact source",
            suggested_scope=MemoryScope.PROJECT,
        ),
        proposed_by="agent",
    )
    assert await search.search(first, "SQLite") == ()
    record, revision = await repo.confirm_candidate(
        first,
        candidate.candidate_id,
        expected_revision=1,
        content_hash=candidate.content_hash,
        scope=MemoryScope.PROJECT,
    )
    assert revision.memory_id == record.memory_id
    # Confirmation commits the fact first; search projection is delivered by the outbox.
    assert await search.search(first, "SQLite") == ()
    assert await outbox.drain_once() == 1
    assert len(await search.search(first, "SQLite")) == 1
    assert await search.search(access(tmp_path, project="project-b"), "SQLite") == ()


@pytest.mark.asyncio
async def test_actor_private_memory_is_visible_across_projects_but_not_actors(tmp_path: Path) -> None:
    storage = MemoryStorage(tmp_path / "memory")
    await storage.initialize()
    repo = storage.repository
    outbox, search, _ = await search_stack(tmp_path, storage)
    first = access(tmp_path)
    candidate = await repo.create_candidate(
        first,
        MemoryCandidateInput(MemoryKind.USER_PREFERENCE, "Response style", "Prefer concise answers", suggested_scope=MemoryScope.ACTOR_PRIVATE),
        proposed_by="user",
    )
    await repo.confirm_candidate(first, candidate.candidate_id, expected_revision=1, content_hash=candidate.content_hash, scope=MemoryScope.ACTOR_PRIVATE)
    assert await outbox.drain_once() == 1
    assert len(await search.search(access(tmp_path, project="project-b"), "concise")) == 1
    assert await search.search(access(tmp_path, project="project-b", actor="actor-b"), "concise") == ()


@pytest.mark.asyncio
async def test_search_splits_chinese_punctuation_in_natural_language_query(tmp_path: Path) -> None:
    storage = MemoryStorage(tmp_path / "memory")
    await storage.initialize()
    repo = storage.repository
    outbox, search, _ = await search_stack(tmp_path, storage)
    current = access(tmp_path)
    candidate = await repo.create_candidate(
        current,
        MemoryCandidateInput(
            MemoryKind.USER_PREFERENCE,
            "用户姓名",
            "用户名叫李瑞",
            suggested_scope=MemoryScope.PROJECT,
        ),
        proposed_by="agent",
    )
    await repo.confirm_candidate(
        current, candidate.candidate_id, expected_revision=1,
        content_hash=candidate.content_hash, scope=MemoryScope.PROJECT,
    )
    await outbox.drain_once()

    results = await search.search(current, "用户的名字、称呼、姓名")

    assert len(results) == 1
    assert results[0].content == "用户名叫李瑞"


@pytest.mark.asyncio
async def test_candidate_confirmation_is_optimistic(tmp_path: Path) -> None:
    storage = MemoryStorage(tmp_path / "memory")
    await storage.initialize()
    repo = storage.repository
    current = access(tmp_path)
    candidate = await repo.create_candidate(
        current,
        MemoryCandidateInput(MemoryKind.WORKING_FEEDBACK, "Feedback", "Keep tests focused"),
        proposed_by="agent",
    )
    with pytest.raises(MemoryRevisionConflictError):
        await repo.confirm_candidate(current, candidate.candidate_id, expected_revision=2, content_hash=candidate.content_hash, scope=MemoryScope.PROJECT)


@pytest.mark.asyncio
async def test_confirmation_transaction_rejects_verified_experience_without_fact_source(tmp_path: Path) -> None:
    storage = MemoryStorage(tmp_path / "memory")
    await storage.initialize()
    repo = storage.repository
    current = access(tmp_path)
    candidate = await repo.create_candidate(
        current,
        MemoryCandidateInput(
            MemoryKind.VERIFIED_EXPERIENCE, "Deployment verification",
            "The deployment passed its health verification.",
            sources=(MemorySourceRef("session_message", "session-message:m1"),),
        ),
        proposed_by="agent",
    )

    with pytest.raises(MemorySourceDeniedError):
        await repo.confirm_candidate(
            current, candidate.candidate_id, expected_revision=candidate.revision,
            content_hash=candidate.content_hash, scope=MemoryScope.PROJECT,
        )


@pytest.mark.asyncio
async def test_repository_rechecks_copy_origin_inside_confirmation_transaction(tmp_path: Path) -> None:
    storage = MemoryStorage(tmp_path / "memory")
    await storage.initialize()
    repo = storage.repository
    source = access(tmp_path)
    target = access(tmp_path, project="project-b")
    original = await repo.create_candidate(
        source,
        MemoryCandidateInput(MemoryKind.PROJECT_CONTEXT, "Origin", "Original fact"),
        proposed_by="user",
    )
    record, revision = await repo.confirm_candidate(
        source, original.candidate_id, expected_revision=1,
        content_hash=original.content_hash, scope=MemoryScope.PROJECT,
    )
    copied = await repo.create_candidate(
        target,
        MemoryCandidateInput(
            MemoryKind.PROJECT_CONTEXT, "Copy", "Original fact",
            sources=(MemorySourceRef("memory_copy", revision.revision_id, content_hash=revision.content_hash),),
        ),
        proposed_by="user_copy",
    )
    await repo.purge(source, record.memory_id)

    with pytest.raises(MemorySourceDeniedError):
        await repo.confirm_candidate(
            target, copied.candidate_id, expected_revision=copied.revision,
            content_hash=copied.content_hash, scope=MemoryScope.PROJECT,
        )


@pytest.mark.asyncio
async def test_retrieval_projection_can_be_rebuilt(tmp_path: Path) -> None:
    storage = MemoryStorage(tmp_path / "memory")
    await storage.initialize()
    repo = storage.repository
    outbox, search, index = await search_stack(tmp_path, storage)
    current = access(tmp_path)
    candidate = await repo.create_candidate(current, MemoryCandidateInput(MemoryKind.PROJECT_CONTEXT, "Rebuild", "Trigram projection"), proposed_by="agent")
    record, _ = await repo.confirm_candidate(current, candidate.candidate_id, expected_revision=1, content_hash=candidate.content_hash, scope=MemoryScope.PROJECT)
    await outbox.drain_once()
    assert len(await search.search(current, "Trigram")) == 1
    await index.delete((record.memory_id,))
    assert await search.search(current, "Trigram") == ()
    await outbox.rebuild()
    assert len(await search.search(current, "Trigram")) == 1


@pytest.mark.asyncio
async def test_schema_upgrade_backs_up_existing_store_but_not_new_store(tmp_path: Path) -> None:
    root = tmp_path / "memory"
    storage = MemoryStorage(root)
    await storage.initialize()
    assert not (root / "memory.pre-v1.sqlite").exists()

    connection = storage.connect()
    connection.execute("UPDATE memory_schema SET version=2")
    connection.commit()
    connection.close()
    await storage.initialize()

    assert (root / "memory.pre-v2.sqlite").exists()


@pytest.mark.asyncio
async def test_memory_mutations_write_a_replayable_session_activity_journal(tmp_path: Path) -> None:
    storage = MemoryStorage(tmp_path / "memory")
    await storage.initialize()
    repo = storage.repository
    current = access(tmp_path)
    candidate = await repo.create_candidate(
        current,
        MemoryCandidateInput(MemoryKind.PROJECT_CONTEXT, "Queue policy", "Use the durable queue."),
        proposed_by="agent",
    )
    record, _ = await repo.confirm_candidate(
        current, candidate.candidate_id, expected_revision=candidate.revision,
        content_hash=candidate.content_hash, scope=MemoryScope.PROJECT,
    )
    await repo.retire(current, record.memory_id)
    await repo.purge(current, record.memory_id)

    entries = await storage.activity_journal.list_activities(current.session_id)
    assert [item.kind for item in entries] == [
        MemoryActivityKind.CANDIDATE_PROPOSED,
        MemoryActivityKind.CANDIDATE_CONFIRMED,
        MemoryActivityKind.MEMORY_RETIRED,
        MemoryActivityKind.MEMORY_PURGED,
    ]
    assert all(item.session_id == current.session_id for item in entries)
    assert all("durable queue" not in item.title.lower() for item in entries)
