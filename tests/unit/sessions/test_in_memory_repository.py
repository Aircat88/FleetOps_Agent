from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from fleetops.application.ports.session_repository import (
    SessionRecord,
    SessionStatus,
    SessionUsage,
)
from fleetops.infrastructure.session.in_memory import (
    DuplicateSessionError,
    InMemorySessionRepository,
)


class MutableClock:
    def __init__(self, value: datetime) -> None:
        self.value = value

    def __call__(self) -> datetime:
        return self.value


def record(now: datetime, *, session_id: str = "s-1") -> SessionRecord[dict]:
    return SessionRecord(
        session_id=session_id,
        actor_id="actor-1",
        environment_id="demo",
        agent_id="fleetops",
        agent_version="v1",
        workflow_id="workflow",
        workflow_version="v1",
        prompt_version="prompt-v1",
        model_id="fake-model",
        tool_names=("tool_one",),
        policy_version="policy-v1",
        state={"messages": ["hello"]},
        status=SessionStatus.OPEN,
        revision=1,
        run_ids=("run-1",),
        created_at=now,
        updated_at=now,
        expires_at=now + timedelta(minutes=30),
        usage=SessionUsage(total_runs=1),
    )


@pytest.mark.asyncio
async def test_create_rejects_duplicate_and_get_returns_defensive_copy():
    now = datetime(2026, 7, 24, tzinfo=timezone.utc)
    repository = InMemorySessionRepository[dict](clock=lambda: now)
    original = record(now)
    await repository.create(original)

    first = await repository.get("s-1")
    assert first is not None
    first.state["messages"].append("mutated")
    second = await repository.get("s-1")

    assert second is not None
    assert second.state == {"messages": ["hello"]}
    with pytest.raises(DuplicateSessionError):
        await repository.create(original)


@pytest.mark.asyncio
async def test_compare_and_set_requires_revision_and_preserves_failed_cas():
    now = datetime(2026, 7, 24, tzinfo=timezone.utc)
    repository = InMemorySessionRepository[dict](clock=lambda: now)
    original = record(now)
    await repository.create(original)
    replacement = replace(
        original,
        revision=2,
        state={"messages": ["updated"]},
        updated_at=now + timedelta(seconds=1),
        expires_at=now + timedelta(minutes=30),
    )

    assert await repository.compare_and_set(replacement, expected_revision=1)
    stale = replace(replacement, revision=2, state={"messages": ["stale"]})
    assert not await repository.compare_and_set(stale, expected_revision=1)
    stored = await repository.get("s-1")

    assert stored is not None
    assert stored.revision == 2
    assert stored.state == {"messages": ["updated"]}
    with pytest.raises(ValueError, match="immutable"):
        await repository.compare_and_set(
            replace(replacement, actor_id="actor-2", revision=3),
            expected_revision=2,
        )


@pytest.mark.asyncio
async def test_idle_expiry_uses_utc_and_delete_is_scoped():
    now = datetime(2026, 7, 24, tzinfo=timezone.utc)
    clock = MutableClock(now)
    repository = InMemorySessionRepository[dict](clock=clock)
    await repository.create(record(now, session_id="s-1"))
    await repository.create(record(now, session_id="s-2"))
    clock.value = now + timedelta(minutes=31)

    expired = await repository.get("s-1")
    assert expired is not None
    assert expired.status is SessionStatus.EXPIRED
    assert expired.revision == 2
    assert expired.updated_at.utcoffset() == timedelta(0)

    await repository.delete("s-1")
    assert await repository.get("s-1") is None
    assert await repository.get("s-2") is not None


def test_session_contract_requires_utc_and_nonnegative_usage():
    now = datetime(2026, 7, 24, tzinfo=timezone.utc)
    with pytest.raises(ValueError, match="negative"):
        SessionUsage(total_tokens=-1)
    with pytest.raises(ValueError, match="UTC aware"):
        replace(record(now), created_at=now.replace(tzinfo=None))
