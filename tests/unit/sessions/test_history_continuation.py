from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone

import pytest

from fleetops.agents.fleetops.session_schemas import SessionErrorCode, SessionServiceError
from fleetops.agents.fleetops.session_store import MessageKind, MessageRecord, MessageRole, SessionMode, SessionStatus
from fleetops.bootstrap.application import build_fleetops_application
from fleetops.config.application import FleetOpsSettings
from fleetops.testing.fake_llm import FakeLLM


@pytest.mark.asyncio
async def test_expired_history_is_readable_and_continues_without_authority(tmp_path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    settings = FleetOpsSettings(
        workspace_root=workspace,
        app_data_root=tmp_path / "data",
        session_db_path=tmp_path / "data" / "sessions.sqlite3",
        artifact_root=tmp_path / "data" / "artifacts",
        credential_store_path=tmp_path / "data" / "credentials.json",
        audit_path=tmp_path / "data" / "audit.jsonl",
        trace_path=tmp_path / "data" / "trace.jsonl",
        trace_enabled=False,
        _env_file=None,
    )
    application = build_fleetops_application(FakeLLM(()), application_settings=settings)
    await application.start()
    try:
        metadata = await application.sessions.create_session(
            environment_id="demo", actor_id="fleetops-webui"
        )
        now = datetime.now(timezone.utc)
        for sequence, (role, kind, content) in enumerate((
            (MessageRole.USER, MessageKind.TEXT, "Investigate the old incident"),
            (MessageRole.ASSISTANT, MessageKind.TEXT, "The old incident was reviewed."),
            (MessageRole.TOOL, MessageKind.TOOL_RESULT, "internal tool result"),
        ), start=1):
            await application.session_store.append_message(MessageRecord(
                message_id=f"old-{sequence}", session_id=metadata.session_id,
                run_id=None, sequence=sequence, role=role, kind=kind,
                content=content, protocol={}, coverage_start_message_id=None,
                coverage_end_message_id=None, tail_start_message_id=None,
                created_at=now,
            ))
        source = await application.session_store.get_session(metadata.session_id)
        assert source is not None
        expired = replace(
            source, status=SessionStatus.EXPIRED,
            revision=source.revision + 1, updated_at=now,
        )
        assert await application.session_store.compare_and_set_session(
            expired, expected_revision=source.revision
        )

        history = await application.sessions.read_session_history(
            session_id=source.session_id, actor_id="fleetops-webui"
        )
        assert history.metadata.status is SessionStatus.EXPIRED
        assert [item.content for item in history.replay if item.kind in {"user", "assistant"}] == [
            "Investigate the old incident", "The old incident was reviewed."
        ]
        with pytest.raises(SessionServiceError) as blocked:
            await application.sessions.submit_message(
                session_id=source.session_id, user_input="continue unsafely",
                actor_id="fleetops-webui", expected_revision=expired.revision,
            )
        assert blocked.value.code is SessionErrorCode.CLOSED

        continued = await application.sessions.continue_from_history(
            source_session_id=source.session_id, actor_id="fleetops-webui"
        )
        assert continued.session_id != source.session_id
        assert continued.status is SessionStatus.OPEN
        assert continued.mode == SessionMode.APPROVAL_REQUIRED.value
        assert continued.machine_scope == ()
        copied = await application.session_store.list_messages(continued.session_id)
        assert [(item.role, item.content) for item in copied] == [
            (MessageRole.USER, "Investigate the old incident"),
            (MessageRole.ASSISTANT, "The old incident was reviewed."),
        ]
        assert all(item.run_id is None for item in copied)
        assert all(item.protocol["continued_from_session_id"] == source.session_id for item in copied)
        assert await application.session_store.list_tool_calls(continued.session_id) == ()
        assert await application.session_store.list_interactions(continued.session_id) == ()
    finally:
        await application.close()
