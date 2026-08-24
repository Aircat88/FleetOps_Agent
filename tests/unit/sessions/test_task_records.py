from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from fleetops.agents.fleetops.plan import UpdateTaskRecordInput
from fleetops.agents.fleetops.session_store import (
    MessageKind,
    MessageRecord,
    MessageRole,
    RunRecord,
    RunStatus,
    SessionMode,
    SessionPhase,
    SessionRecord,
    SessionStatus,
)
from fleetops.infrastructure.session.sqlite import SQLiteSessionStore
from fleetops.domain.project import ProjectRecord, ProjectStatus


def _session(now: datetime) -> SessionRecord:
    return SessionRecord(
        session_id="session-1",
        actor_id="actor-1",
        environment_id="demo",
        agent_id="fleetops",
        agent_version="v1",
        workflow_id="workflow",
        workflow_version="v1",
        prompt_version="prompt",
        model_id="model",
        tool_names=("update_task_record",),
        policy_version="policy",
        status=SessionStatus.OPEN,
        phase=SessionPhase.DISCUSSION,
        mode=SessionMode.APPROVAL_REQUIRED,
        workspace_root="D:\\workspace",
        machine_scope=(),
        scope_revision=1,
        config_revision=1,
        revision=1,
        created_at=now,
        updated_at=now,
        expires_at=now + timedelta(hours=1),
        project_id="project-1",
    )


async def _create_project(store: SQLiteSessionStore, now: datetime) -> None:
    await store.create_project(ProjectRecord(
        project_id="project-1", actor_id="actor-1", display_name="workspace",
        workspace_root="D:\\workspace", status=ProjectStatus.ACTIVE, revision=1,
        created_at=now, updated_at=now,
    ))


def _content(status: str = "in_progress") -> UpdateTaskRecordInput:
    return UpdateTaskRecordInput.model_validate({
        "goal": "complete the complex task",
        "steps": [{
            "local_ref": "inspect",
            "title": "Inspect current state",
            "status": status,
            "verification_intent": "capture the current facts",
        }],
    })


def test_task_record_model_rejects_runtime_metadata():
    with pytest.raises(ValidationError):
        UpdateTaskRecordInput.model_validate({
            **_content().model_dump(mode="json"),
            "revision": 1,
        })


@pytest.mark.asyncio
async def test_sqlite_task_record_revision_is_runtime_owned(tmp_path):
    store = SQLiteSessionStore(tmp_path / "sessions.sqlite3")
    await store.initialize()
    now = datetime.now(timezone.utc)
    await _create_project(store, now)
    await store.create_session(_session(now))
    assert await store.claim_run(
        RunRecord(
            run_id="run-1",
            session_id="session-1",
            trigger="user",
            status=RunStatus.RUNNING,
            model_id="model",
            agent_snapshot={},
            workflow_snapshot={},
            prompt_snapshot={},
            toolset_snapshot={},
            policy_snapshot={},
            started_at=now,
            completed_at=None,
        ),
        expected_session_revision=1,
    )
    await store.append_message(MessageRecord(
        message_id="root-1",
        session_id="session-1",
        run_id="run-1",
        sequence=1,
        role=MessageRole.USER,
        kind=MessageKind.TEXT,
        content="Do the task",
        protocol={},
        coverage_start_message_id=None,
        coverage_end_message_id=None,
        tail_start_message_id=None,
        created_at=now,
    ))

    first = await store.update_task_record("session-1", "root-1", _content())
    second = await store.update_task_record(
        "session-1", "root-1", _content("completed")
    )

    assert first.revision == 1
    assert second.revision == 2
    assert second.task_record_id != first.task_record_id
    assert second.created_at == first.created_at
    assert second.content.steps[0].status == "completed"
    assert await store.get_latest_task_record("session-1", "root-1") == second
    assert (await store.get_storage_usage("session-1")).task_record_count == 2


@pytest.mark.asyncio
async def test_task_record_requires_authoritative_root_user_message(tmp_path):
    store = SQLiteSessionStore(tmp_path / "sessions.sqlite3")
    await store.initialize()
    now = datetime.now(timezone.utc)
    await _create_project(store, now)
    await store.create_session(_session(now))

    with pytest.raises(ValueError, match="root user message"):
        await store.update_task_record("session-1", "missing", _content())
