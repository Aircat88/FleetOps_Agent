from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3

import pytest

from fleetops.application.services.project_service import ProjectService, ProjectServiceError
from fleetops.bootstrap.application import build_fleetops_application
from fleetops.config.application import FleetOpsSettings
from fleetops.infrastructure.session.sqlite import SQLiteSessionStore
from fleetops.llm.types import ModelCapabilities
from fleetops.testing.fake_llm import FakeLLM
from fleetops.webui.ws_protocol import INBOUND_FRAME_ADAPTER
from fleetops.agents.fleetops.session_schemas import SessionErrorCode, SessionServiceError
from fleetops.agents.fleetops.session_store import SessionMode, SessionStatus


@pytest.mark.asyncio
async def test_same_actor_can_create_independent_projects_for_the_same_directory(tmp_path: Path) -> None:
    store = SQLiteSessionStore(tmp_path / "sessions.sqlite3")
    await store.initialize()
    service = ProjectService(store)

    first = await service.create_project(
        actor_id="actor-a", display_name="Operations", workspace_root=str(tmp_path)
    )
    second = await service.create_project(
        actor_id="actor-a", display_name="Operations", workspace_root=str(tmp_path)
    )

    assert first.project_id != second.project_id
    assert {item.project_id for item in await service.list_projects(actor_id="actor-a")} == {
        first.project_id, second.project_id,
    }


@pytest.mark.asyncio
async def test_archived_project_is_not_an_execution_scope(tmp_path: Path) -> None:
    store = SQLiteSessionStore(tmp_path / "sessions.sqlite3")
    await store.initialize()
    service = ProjectService(store)
    project = await service.create_project(
        actor_id="actor-a", display_name="Operations", workspace_root=str(tmp_path)
    )
    await service.set_archived(
        project_id=project.project_id, actor_id="actor-a", archived=True,
        expected_revision=project.revision,
    )

    with pytest.raises(ProjectServiceError, match="archived") as error:
        await service.access_context(
            project_id=project.project_id, actor_id="actor-a", session_id="s-1",
            environment_id="demo",
        )
    assert error.value.code == "project_archived"


@pytest.mark.asyncio
async def test_sessions_are_bound_to_the_selected_project_even_for_the_same_directory(tmp_path: Path) -> None:
    settings = FleetOpsSettings(
        workspace_root=tmp_path / "workspace", app_data_root=tmp_path / "data",
        session_db_path=tmp_path / "sessions.sqlite3", artifact_root=tmp_path / "artifacts",
        credential_store_path=tmp_path / "credentials.json", audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl", trace_enabled=False, _env_file=None,
    )
    application = build_fleetops_application(
        FakeLLM([], model_id="fake-model", capabilities=ModelCapabilities(True, False, True, 128_000)),
        application_settings=settings,
    )
    await application.start()
    assert application.projects is not None
    first = await application.projects.create_project(
        actor_id="actor-a", display_name="same", workspace_root=str(settings.workspace_root)
    )
    second = await application.projects.create_project(
        actor_id="actor-a", display_name="same", workspace_root=str(settings.workspace_root)
    )
    first_session = await application.sessions.create_session(
        environment_id="demo", actor_id="actor-a", project_id=first.project_id
    )
    second_session = await application.sessions.create_session(
        environment_id="demo", actor_id="actor-a", project_id=second.project_id
    )
    assert first_session.project_id == first.project_id
    assert second_session.project_id == second.project_id
    await application.projects.set_archived(
        project_id=first.project_id, actor_id="actor-a", archived=True,
        expected_revision=first.revision,
    )
    with pytest.raises(Exception, match="Archived projects"):
        await application.sessions.create_session(
            environment_id="demo", actor_id="actor-a", project_id=first.project_id
        )
    await application.close()


@pytest.mark.asyncio
async def test_deleting_project_removes_local_conversations_but_preserves_workspace_files(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    sentinel = workspace / "keep-me.txt"
    sentinel.write_text("source data", encoding="utf-8")
    settings = FleetOpsSettings(
        workspace_root=workspace, app_data_root=tmp_path / "data",
        session_db_path=tmp_path / "sessions.sqlite3", artifact_root=tmp_path / "artifacts",
        credential_store_path=tmp_path / "credentials.json", audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl", trace_enabled=False, _env_file=None,
    )
    application = build_fleetops_application(
        FakeLLM([], model_id="fake-model", capabilities=ModelCapabilities(True, False, True, 128_000)),
        application_settings=settings,
    )
    await application.start()
    try:
        assert application.projects is not None
        project = await application.projects.create_project(
            actor_id="actor-a", display_name="Operations", workspace_root=str(workspace),
        )
        first = await application.sessions.create_session(
            environment_id="demo", actor_id="actor-a", project_id=project.project_id,
        )
        second = await application.sessions.create_session(
            environment_id="demo", actor_id="actor-a", project_id=project.project_id,
        )

        result = await application.projects.delete_project(
            project_id=project.project_id, actor_id="actor-a", expected_revision=project.revision,
        )

        assert result.deleted_session_ids == tuple(sorted((first.session_id, second.session_id)))
        assert await application.session_store.get_project(project.project_id) is None
        assert await application.session_store.get_session(first.session_id) is None
        assert await application.session_store.get_session(second.session_id) is None
        assert sentinel.read_text(encoding="utf-8") == "source data"
    finally:
        await application.close()


@pytest.mark.asyncio
async def test_deleting_project_rejects_a_running_conversation(tmp_path: Path) -> None:
    settings = FleetOpsSettings(
        workspace_root=tmp_path / "workspace", app_data_root=tmp_path / "data",
        session_db_path=tmp_path / "sessions.sqlite3", artifact_root=tmp_path / "artifacts",
        credential_store_path=tmp_path / "credentials.json", audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl", trace_enabled=False, _env_file=None,
    )
    application = build_fleetops_application(
        FakeLLM([], model_id="fake-model", capabilities=ModelCapabilities(True, False, True, 128_000)),
        application_settings=settings,
    )
    await application.start()
    try:
        assert application.projects is not None
        project = await application.projects.create_project(
            actor_id="actor-a", display_name="Operations", workspace_root=str(settings.workspace_root),
        )
        session = await application.sessions.create_session(
            environment_id="demo", actor_id="actor-a", project_id=project.project_id,
        )
        record = await application.session_store.get_session(session.session_id)
        assert record is not None
        assert await application.session_store.compare_and_set_session(
            replace(record, status=SessionStatus.RUNNING, revision=record.revision + 1,
                    updated_at=datetime.now(timezone.utc)),
            expected_revision=record.revision,
        )

        with pytest.raises(ProjectServiceError) as caught:
            await application.projects.delete_project(
                project_id=project.project_id, actor_id="actor-a", expected_revision=project.revision,
            )
        assert caught.value.code == "project_busy"
        assert await application.session_store.get_project(project.project_id) is not None
    finally:
        await application.close()


@pytest.mark.asyncio
async def test_archived_project_blocks_existing_session_runs_until_restored(tmp_path: Path) -> None:
    settings = FleetOpsSettings(
        workspace_root=tmp_path / "workspace", app_data_root=tmp_path / "data",
        session_db_path=tmp_path / "sessions.sqlite3", artifact_root=tmp_path / "artifacts",
        credential_store_path=tmp_path / "credentials.json", audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl", trace_enabled=False, _env_file=None,
    )
    application = build_fleetops_application(
        FakeLLM([], model_id="fake-model", capabilities=ModelCapabilities(True, False, True, 128_000)),
        application_settings=settings,
    )
    await application.start()
    try:
        assert application.projects is not None
        project = await application.projects.create_project(
            actor_id="actor-a", display_name="Operations", workspace_root=str(settings.workspace_root),
        )
        session = await application.sessions.create_session(
            environment_id="demo", actor_id="actor-a", project_id=project.project_id,
        )
        archived = await application.projects.set_archived(
            project_id=project.project_id, actor_id="actor-a", archived=True,
            expected_revision=project.revision,
        )

        with pytest.raises(SessionServiceError) as caught:
            await application.sessions.submit_message(
                session_id=session.session_id, user_input="continue", actor_id="actor-a",
                expected_revision=session.revision,
            )
        assert caught.value.code is SessionErrorCode.PROJECT_ARCHIVED

        restored = await application.projects.set_archived(
            project_id=project.project_id, actor_id="actor-a", archived=False,
            expected_revision=archived.revision,
        )
        replacement = await application.sessions.create_session(
            environment_id="demo", actor_id="actor-a", project_id=restored.project_id,
        )
        assert replacement.project_id == project.project_id
    finally:
        await application.close()


@pytest.mark.asyncio
async def test_session_project_identity_cannot_be_transferred_between_shared_directories(
    tmp_path: Path,
) -> None:
    settings = FleetOpsSettings(
        workspace_root=tmp_path / "workspace", app_data_root=tmp_path / "data",
        session_db_path=tmp_path / "sessions.sqlite3", artifact_root=tmp_path / "artifacts",
        credential_store_path=tmp_path / "credentials.json", audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl", trace_enabled=False, _env_file=None,
    )
    application = build_fleetops_application(
        FakeLLM([], model_id="fake-model", capabilities=ModelCapabilities(True, False, True, 128_000)),
        application_settings=settings,
    )
    await application.start()
    try:
        assert application.projects is not None
        first = await application.projects.create_project(
            actor_id="actor-a", display_name="same", workspace_root=str(settings.workspace_root),
        )
        second = await application.projects.create_project(
            actor_id="actor-a", display_name="same", workspace_root=str(settings.workspace_root),
        )
        session = await application.sessions.create_session(
            environment_id="demo", actor_id="actor-a", project_id=first.project_id,
        )
        record = await application.session_store.get_session(session.session_id)
        assert record is not None

        moved = replace(
            record,
            project_id=second.project_id,
            revision=record.revision + 1,
            updated_at=datetime.now(timezone.utc),
        )
        assert not await application.session_store.compare_and_set_session(
            moved, expected_revision=record.revision
        )
        assert (await application.session_store.get_session(session.session_id)).project_id == first.project_id

        with sqlite3.connect(settings.session_db_path) as connection, pytest.raises(
            sqlite3.IntegrityError, match="session identity fields are immutable"
        ):
            connection.execute(
                "UPDATE sessions SET project_id=? WHERE session_id=?",
                (second.project_id, session.session_id),
            )
    finally:
        await application.close()


@pytest.mark.asyncio
async def test_archived_project_rejects_all_session_writes_but_resumes_after_restore(
    tmp_path: Path,
) -> None:
    settings = FleetOpsSettings(
        workspace_root=tmp_path / "workspace", app_data_root=tmp_path / "data",
        session_db_path=tmp_path / "sessions.sqlite3", artifact_root=tmp_path / "artifacts",
        credential_store_path=tmp_path / "credentials.json", audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl", trace_enabled=False, _env_file=None,
    )
    application = build_fleetops_application(
        FakeLLM([], model_id="fake-model", capabilities=ModelCapabilities(True, False, True, 128_000)),
        application_settings=settings,
    )
    await application.start()
    try:
        assert application.projects is not None
        project = await application.projects.create_project(
            actor_id="actor-a", display_name="Operations", workspace_root=str(settings.workspace_root),
        )
        session = await application.sessions.create_session(
            environment_id="demo", actor_id="actor-a", project_id=project.project_id,
        )
        record = await application.session_store.get_session(session.session_id)
        assert record is not None
        expired = replace(
            record,
            expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
            revision=record.revision + 1,
            updated_at=datetime.now(timezone.utc),
        )
        assert await application.session_store.compare_and_set_session(
            expired, expected_revision=record.revision
        )
        archived = await application.projects.set_archived(
            project_id=project.project_id, actor_id="actor-a", archived=True,
            expected_revision=project.revision,
        )

        async def rejects_archived(operation) -> None:
            with pytest.raises(SessionServiceError) as caught:
                await operation()
            assert caught.value.code is SessionErrorCode.PROJECT_ARCHIVED

        await rejects_archived(lambda: application.sessions.set_mode(
            session_id=session.session_id, actor_id="actor-a", expected_revision=expired.revision,
            mode=SessionMode.FULL_AUTO,
        ))
        await rejects_archived(lambda: application.sessions.set_model(
            session_id=session.session_id, actor_id="actor-a", expected_revision=expired.revision,
            model_id="fake-model",
        ))
        await rejects_archived(lambda: application.sessions.set_machine_scope(
            session_id=session.session_id, actor_id="actor-a", expected_revision=expired.revision,
            machine_ids=(),
        ))
        await rejects_archived(lambda: application.sessions.close_session(
            session_id=session.session_id, actor_id="actor-a", expected_revision=expired.revision,
        ))
        await rejects_archived(lambda: application.sessions.cleanup_session_data(
            session_id=session.session_id, actor_id="actor-a", expected_revision=expired.revision,
        ))
        assert await application.sessions.expire_due_sessions() == ()
        assert (await application.session_store.get_session(session.session_id)).status.value == "open"

        restored = await application.projects.set_archived(
            project_id=project.project_id, actor_id="actor-a", archived=False,
            expected_revision=archived.revision,
        )
        updated = await application.sessions.set_mode(
            session_id=session.session_id, actor_id="actor-a", expected_revision=expired.revision,
            mode=SessionMode.FULL_AUTO,
        )
        assert restored.status.value == "active"
        assert updated.mode == "full_auto"
    finally:
        await application.close()


def test_websocket_new_chat_requires_a_project_id() -> None:
    frame = INBOUND_FRAME_ADAPTER.validate_python({"type": "new_chat", "project_id": "p-1"})
    assert frame.project_id == "p-1"
    with pytest.raises(Exception):
        INBOUND_FRAME_ADAPTER.validate_python({"type": "new_chat"})
