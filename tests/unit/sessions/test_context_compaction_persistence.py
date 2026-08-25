from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from fleetops.agents.fleetops.session_store import (
    ContextCompactionRecord, MessageKind, MessageRecord, MessageRole, RunRecord,
    RunStatus, SessionMode, SessionPhase, SessionRecord, SessionStatus,
)
from fleetops.domain.project import ProjectRecord, ProjectStatus
from fleetops.infrastructure.session.sqlite import SQLiteSessionStore


@pytest.mark.asyncio
async def test_context_compaction_is_exported_as_structured_replay_metadata(tmp_path) -> None:
    store = SQLiteSessionStore(tmp_path / "sessions.sqlite3")
    await store.initialize()
    now = datetime.now(timezone.utc)
    await store.create_project(ProjectRecord(
        "project", "actor", "project", str(tmp_path.resolve()), ProjectStatus.ACTIVE, 1, now, now,
    ))
    await store.create_session(SessionRecord(
        "session", "actor", "env", "agent", "v1", "workflow", "v1", "prompt", "model", (),
        "policy", SessionStatus.OPEN, SessionPhase.DISCUSSION, SessionMode.APPROVAL_REQUIRED,
        str(tmp_path.resolve()), (), 1, 1, 1, now, now, now + timedelta(hours=1), "project",
    ))
    assert await store.claim_run(RunRecord(
        "run", "session", "user", RunStatus.RUNNING, "model", {}, {}, {}, {}, {}, now, None,
    ), expected_session_revision=1)
    for sequence, message_id, kind, content in (
        (1, "m1", MessageKind.TEXT, "original user request"),
        (2, "m2", MessageKind.TEXT, "assistant result"),
        (3, "m3", MessageKind.COMPACTION, "1. Primary Request and Intent\n- request"),
    ):
        await store.append_message(MessageRecord(
            message_id, "session", "run", sequence, MessageRole.SYSTEM, kind,
            content, {"strategy": "llm_claude_snapshot_v3"},
            "m1" if sequence == 3 else None, "m2" if sequence == 3 else None,
            "m3" if sequence == 3 else None, now,
        ))
    record = ContextCompactionRecord(
        "compact-1", "session", "run", "m3", "llm_claude_snapshot_v3", "automatic",
        "m1", "m2", "m3", 600, 120, ("session_scope",), None, now,
        "context.compaction", "2.0.0", "a" * 64,
    )
    await store.append_context_compaction(record)

    assert await store.list_context_compactions("session") == (record,)
    session = await store.get_session("session")
    assert session is not None
    updated = replace(
        session, disabled_plugin_ids=("memory",),
        config_revision=session.config_revision + 1,
        revision=session.revision + 1, updated_at=now,
    )
    assert await store.compare_and_set_session(updated, expected_revision=session.revision)
    assert (await store.get_session("session")).disabled_plugin_ids == ("memory",)
    circuit_source = await store.get_session("session")
    assert circuit_source is not None
    circuit = replace(
        circuit_source, compaction_failure_count=3,
        auto_compaction_circuit_open=True,
        revision=circuit_source.revision + 1, updated_at=now,
    )
    assert await store.compare_and_set_session(
        circuit, expected_revision=circuit_source.revision
    )
    assert (await store.get_session("session")).auto_compaction_circuit_open is True
    snapshot = await store.export_session_snapshot("session")
    assert snapshot is not None
    assert snapshot["context_compactions"][0]["before_tokens"] == 600
    assert snapshot["context_compactions"][0]["prompt_runtime_sha256"] == "a" * 64
