from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from fleetops.agent_runtime.events import RuntimeEvent, RuntimeEventType
from fleetops.agents.fleetops.session_store import (
    RunRecord, RunStatus, SessionMode, SessionPhase, SessionRecord, SessionStatus,
)
from fleetops.context.event_delivery import RuntimeEventOutbox
from fleetops.domain.project import ProjectRecord, ProjectStatus
from fleetops.infrastructure.session.sqlite import SQLiteSessionStore


async def _store(tmp_path) -> SQLiteSessionStore:
    store = SQLiteSessionStore(tmp_path / "sessions.sqlite3")
    await store.initialize()
    now = datetime.now(timezone.utc)
    await store.create_project(ProjectRecord(
        "project-1", "actor-1", "project", str(tmp_path.resolve()),
        ProjectStatus.ACTIVE, 1, now, now,
    ))
    await store.create_session(SessionRecord(
        session_id="session-1", actor_id="actor-1", environment_id="test",
        agent_id="fleetops", agent_version="test", workflow_id="workflow",
        workflow_version="test", prompt_version="test", model_id="model",
        tool_names=(), policy_version="test", status=SessionStatus.OPEN,
        phase=SessionPhase.DISCUSSION, mode=SessionMode.APPROVAL_REQUIRED,
        workspace_root=str(tmp_path.resolve()), machine_scope=(), scope_revision=1,
        config_revision=1, revision=1, created_at=now, updated_at=now,
        expires_at=now + timedelta(hours=1), project_id="project-1",
    ))
    assert await store.claim_run(RunRecord(
        "run-1", "session-1", "user", RunStatus.RUNNING, "model", {}, {}, {}, {}, {}, now, None,
    ), expected_session_revision=1)
    return store


class _Subscriber:
    subscription_id = "synthetic"
    event_types = ("agent_turn_completed",)

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.received: list[RuntimeEvent] = []

    async def handle(self, event: RuntimeEvent) -> None:
        if self.fail:
            raise RuntimeError("transient")
        self.received.append(event)


@pytest.mark.asyncio
async def test_durable_outbox_replays_a_failed_delivery_after_restart(tmp_path) -> None:
    store = await _store(tmp_path)
    event = RuntimeEvent(
        RuntimeEventType.AGENT_TURN_COMPLETED, "run-1", 1,
        datetime.now(timezone.utc), {"status": "completed"},
    )
    failing = _Subscriber(fail=True)
    first = RuntimeEventOutbox(
        (("synthetic", failing),), store=store, max_attempts=3,
    )
    await first.publish(event)
    await first.drain(timeout_seconds=0.2)

    succeeding = _Subscriber()
    restarted = RuntimeEventOutbox((("synthetic", succeeding),), store=store)
    await asyncio.sleep(1.05)
    await restarted.start()
    await asyncio.sleep(0.1)
    await restarted.drain()

    assert [item.sequence for item in succeeding.received] == [1]
    snapshot = await store.export_session_snapshot("session-1")
    assert snapshot is not None
    assert snapshot["runtime_event_delivery_outbox"][0]["status"] == "delivered"
