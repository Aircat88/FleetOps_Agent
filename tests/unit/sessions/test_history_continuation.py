from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone

import pytest

from fleetops.agents.fleetops.session_store import MessageKind, MessageRecord, MessageRole, SessionMode, SessionStatus
from fleetops.application.services.prepared_action_service import ReusableGrant
from fleetops.bootstrap.application import build_fleetops_application
from fleetops.config.application import FleetOpsSettings
from fleetops.llm.types import FinishReason, LLMResponse, ModelCapabilities
from fleetops.plugins.memory.instructions import MEMORY_POLICY_PROMPT
from fleetops.testing.fake_llm import FakeLLM
from fleetops.application.services.interaction_service import InteractionKind, InteractionService, InteractionStatus
from tests.fixtures.projects import create_project


@pytest.mark.asyncio
async def test_expired_history_reopens_in_same_session_without_revoking_authority(tmp_path) -> None:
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
        project = await create_project(application, actor_id="fleetops-webui")
        metadata = await application.sessions.create_session(
            environment_id="demo", actor_id="fleetops-webui", project_id=project.project_id,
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
        interaction = InteractionService(application.session_store).create(
            kind=InteractionKind.USER_INPUT,
            session_id=metadata.session_id,
            root_user_message_id="old-1",
            source_run_id="old-run",
            source_call_id=None,
            requested_actor_id="fleetops-webui",
            response_schema={},
            safe_payload={},
        )
        await application.session_store.save_interaction(interaction)
        source = await application.session_store.get_session(metadata.session_id)
        assert source is not None
        grant = ReusableGrant(
            grant_id="grant-history", actor_id="fleetops-webui", session_id=source.session_id,
            tool_name="edit_file", tool_schema_hash="a" * 64,
            operation_family="workspace.edit", workspace_root=source.workspace_root,
            path_scope=("incident.md",), machine_scope=(), identity_refs=(),
            effect_class="write", policy_version=source.policy_version,
            config_revision=source.config_revision,
            session_scope_revision=source.scope_revision,
            created_at=now, expires_at=now.replace(year=now.year + 1),
        )
        await application.session_store.save_reusable_grant(grant)
        expired = replace(
            source, status=SessionStatus.EXPIRED, mode=SessionMode.FULL_AUTO,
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
        continued = await application.session_store.reopen_expired_session(
            source.session_id,
            actor_id="fleetops-webui",
            expected_revision=expired.revision,
            now=now,
            expires_at=now + application.sessions._idle_ttl,
        )
        assert continued is not None
        assert continued.session_id == source.session_id
        current = await application.session_store.get_session(source.session_id)
        assert current is not None
        assert current.status is SessionStatus.OPEN
        assert current.mode is SessionMode.FULL_AUTO
        assert current.scope_revision == expired.scope_revision
        assert current.config_revision == expired.config_revision
        interactions = await application.session_store.list_interactions(source.session_id)
        assert interactions[0].status is InteractionStatus.PENDING
        assert (await application.session_store.list_reusable_grants(source.session_id)) == (grant,)
        replayed = await application.session_store.list_messages(source.session_id)
        assert [(item.role, item.content) for item in replayed if item.kind is MessageKind.TEXT][:2] == [
            (MessageRole.USER, "Investigate the old incident"),
            (MessageRole.ASSISTANT, "The old incident was reviewed."),
        ]
    finally:
        await application.close()


@pytest.mark.asyncio
async def test_new_run_uses_current_runtime_not_legacy_session_snapshot(tmp_path) -> None:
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
    application = build_fleetops_application(
        FakeLLM(
            (LLMResponse(
                text="continued with the current runtime", model="fake-model",
                latency_ms=1, finish_reason=FinishReason.STOP,
            ),),
            capabilities=ModelCapabilities(True, False, True, 128_000),
        ),
        application_settings=settings,
    )
    await application.start()
    try:
        project = await create_project(application, actor_id="fleetops-webui")
        metadata = await application.sessions.create_session(
            environment_id="demo", actor_id="fleetops-webui", project_id=project.project_id,
        )
        created = await application.session_store.get_session(metadata.session_id)
        assert created is not None
        legacy = replace(
            created,
            agent_version="fleetops-main-v11",
            prompt_version="legacy-prompt",
            tool_names=tuple(name for name in created.tool_names if name != "read_skill"),
            policy_version="legacy-policy",
            revision=created.revision + 1,
        )
        assert await application.session_store.compare_and_set_session(
            legacy, expected_revision=created.revision
        )

        continued = await application.sessions.submit_message(
            session_id=legacy.session_id,
            user_input="continue this history",
            actor_id="fleetops-webui",
            expected_revision=legacy.revision,
        )
        run = await application.session_store.get_run(continued.run_id)
    finally:
        await application.close()

    assert run is not None
    assert run.prompt_snapshot["version"] != "legacy-prompt"
    assert run.policy_snapshot["version"] != "legacy-policy"
    assert "names" not in run.toolset_snapshot
    assert "read_skill" in {item["name"] for item in run.toolset_snapshot["tools"]}
    assets = run.prompt_snapshot["plugin_audit_assets"]
    prompts = {
        item["role"]: item for item in assets
        if item.get("kind") == "prompt"
    }
    assert {"agent_policy", "selector", "review"} <= prompts.keys()
    assert prompts["agent_policy"]["runtime_sha256"] == MEMORY_POLICY_PROMPT.runtime_sha256
    contributor = next(item for item in assets if item.get("kind") == "context_contributor")
    assert contributor["id"] == "memory_hint"
    assert contributor["config"]["hint_max_items"] > 0
