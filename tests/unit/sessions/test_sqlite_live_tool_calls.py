from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import datetime, timezone
import json
import hashlib

import pytest

from fleetops.agents.fleetops.tool_calls import ToolCallStatus
from fleetops.agents.fleetops.session_store import MessageKind
from fleetops.agents.fleetops.session_store import SessionMode
from fleetops.agents.fleetops.schemas import FleetOpsResponseStatus
from fleetops.agents.fleetops.session_schemas import SessionServiceError
from fleetops.bootstrap.application import build_fleetops_application
from fleetops.config.application import FleetOpsSettings
from fleetops.config.context import ContextSettings
from fleetops.llm.types import (
    FinishReason,
    LLMRequest,
    LLMResponse,
    LLMRole,
    LLMToolCall,
    ModelCapabilities,
    TokenUsage,
)
from fleetops.llm.events import LLMStreamEvent
from fleetops.testing.fake_llm import FakeLLM, response_events
from fleetops.testing.fake_ports import MemoryAuditPort
from fleetops.application.ports.artifact import RedactionClass
from fleetops.application.services.prepared_action_service import ReusableGrant
from fleetops.agents.fleetops.permission import FleetOpsSessionToolAuthorizer
from fleetops.tools.builtin.edit_file import EditFileInput, EditFileOutput
from fleetops.tools.core.audit import ToolAudit
from fleetops.tools.core.types import (
    ReplaySemantics,
    ToolConvergenceGroup,
    ToolDefinition,
    ToolEffectKind,
    ToolProgressKind,
    ToolRisk,
    ToolTargetKind,
)


def response(
    *, text: str | None = None, tool_calls: tuple[LLMToolCall, ...] = ()
) -> LLMResponse:
    if text is not None and not tool_calls:
        tool_calls = (LLMToolCall(
            id=f"completion-{hashlib.sha256(text.encode()).hexdigest()[:16]}",
            name="fleetops_submit_completion",
            arguments_json=json.dumps({"outcome": "success", "answer": text}),
        ),)
    return LLMResponse(
        text=text,
        tool_calls=tool_calls,
        usage=TokenUsage(input_tokens=3, output_tokens=2, total_tokens=5),
        finish_reason=(FinishReason.TOOL_CALLS if tool_calls else FinishReason.STOP),
        model="fake-model",
        latency_ms=1,
    )


def plain_response(text: str) -> LLMResponse:
    return LLMResponse(
        text=text,
        usage=TokenUsage(input_tokens=3, output_tokens=2, total_tokens=5),
        finish_reason=FinishReason.STOP,
        model="fake-model",
        latency_ms=1,
    )


class ToolThenCompleteLLM:
    model_id = "fake-model"
    capabilities = ModelCapabilities(True, False, True, None)

    def __init__(self, call: LLMToolCall) -> None:
        self.call = call
        self.requests: list[LLMRequest] = []

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMStreamEvent]:
        self.requests.append(request)
        if len(self.requests) == 1:
            current = response(tool_calls=(self.call,))
        else:
            tool_message = next(
                item for item in reversed(request.messages)
                if item.role is LLMRole.TOOL
            )
            payload = json.loads(tool_message.content or "{}")
            if payload["status"] == "success":
                governance = payload["data"]["_fleetops"]
                completion = {
                    "outcome": "success",
                    "answer": "The requested action completed.",
                    "claimed_action_ids": [governance["prepared_action_id"]],
                    "evidence_refs": payload["evidence_refs"],
                }
            else:
                completion = {
                    "outcome": "blocked",
                    "answer": "The requested action was not approved.",
                }
            current = response(tool_calls=(LLMToolCall(
                id=f"complete-{len(self.requests)}",
                name="fleetops_submit_completion",
                arguments_json=json.dumps(completion),
            ),))
        for event in response_events(current):
            yield event


def _edit_definition() -> ToolDefinition:
    from fleetops.tools.builtin.edit_file import _verification

    return ToolDefinition(
        name="edit_file",
        description="test edit",
        input_model=EditFileInput,
        output_model=EditFileOutput,
        read_only=False,
        concurrency_safe=False,
        exclusive=True,
        idempotent=False,
        risk=ToolRisk.MEDIUM,
        timeout_seconds=15,
        effect_kind=ToolEffectKind.WRITE,
        progress_kind=ToolProgressKind.WORKSPACE,
        convergence_group=ToolConvergenceGroup.LOCAL_EXECUTION,
        target_kind=ToolTargetKind.NONE,
        operation_family="workspace.edit",
        authority_owner="workspace_port",
        replay_semantics=ReplaySemantics.NON_REPLAYABLE,
        verification_factory=_verification,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mutation",
    (
        {"path_scope": ("other.txt",)},
        {"machine_scope": ("app-01",)},
        {"identity_refs": ("other-service",)},
        {"actor_id": "other-actor"},
        {"tool_name": "create_file"},
        {"tool_schema_hash": "f" * 64},
        {"operation_family": "workspace.create"},
        {"workspace_root": "D:\\other-workspace"},
        {"effect_class": "read"},
        {"policy_version": "other-policy"},
        {"config_revision": 2},
        {"session_scope_revision": 2},
        {
            "created_at": datetime(1999, 1, 1, tzinfo=timezone.utc),
            "expires_at": datetime(2000, 1, 1, tzinfo=timezone.utc),
        },
        {"revoked_at": datetime(2100, 1, 1, tzinfo=timezone.utc)},
    ),
)
async def test_reusable_grant_requires_an_exact_active_scope(tmp_path, mutation):
    workspace = (tmp_path / "workspace").resolve()
    settings = FleetOpsSettings(
        workspace_root=workspace,
        session_db_path=tmp_path / "sessions.sqlite3",
        artifact_root=tmp_path / "artifacts",
        credential_store_path=tmp_path / "credentials.json",
        audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl",
        trace_enabled=False,
        _env_file=None,
    )
    application = build_fleetops_application(
        FakeLLM(
            (response(text="ready"),),
            model_id="fake-model",
            capabilities=ModelCapabilities(True, False, True, None),
        ),
        application_settings=settings,
    )
    await application.start()
    try:
        turn = await application.sessions.start_session(
            query="start",
            environment_id="demo",
            actor_id="fleetops-console",
        )
        definition = _edit_definition()
        now = datetime.now(timezone.utc)
        grant = ReusableGrant(
            grant_id="grant-exact",
            actor_id="fleetops-console",
            session_id=turn.session_id,
            tool_name=definition.name,
            tool_schema_hash=definition.schema_hash,
            operation_family=definition.operation_family,
            workspace_root=str(workspace),
            path_scope=("test01.md",),
            machine_scope=(),
            identity_refs=(),
            effect_class="write",
            policy_version="fleetops-command-policy-v4-demo",
            config_revision=1,
            session_scope_revision=1,
            created_at=now,
            expires_at=now.replace(year=now.year + 1),
        ).model_copy(update=mutation)
        await application.session_store.save_reusable_grant(grant)
        authorizer = FleetOpsSessionToolAuthorizer(application.session_store)
        matched = await authorizer.matching_grant_id(
            definition,
            {"path": "test01.md"},
            (),
            session_id=turn.session_id,
            workspace_root=str(workspace),
            actor_id="fleetops-console",
            policy_version="fleetops-command-policy-v4-demo",
            identity_refs=(),
        )
    finally:
        await application.close()

    assert matched is None


@pytest.mark.asyncio
async def test_session_mode_change_revokes_active_reusable_grants(tmp_path):
    workspace = (tmp_path / "workspace").resolve()
    settings = FleetOpsSettings(
        workspace_root=workspace,
        session_db_path=tmp_path / "sessions.sqlite3",
        artifact_root=tmp_path / "artifacts",
        credential_store_path=tmp_path / "credentials.json",
        audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl",
        trace_enabled=False,
        _env_file=None,
    )
    application = build_fleetops_application(
        FakeLLM(
            (response(text="ready"),),
            model_id="fake-model",
            capabilities=ModelCapabilities(True, False, True, None),
        ),
        application_settings=settings,
    )
    await application.start()
    try:
        turn = await application.sessions.start_session(
            query="start",
            environment_id="demo",
            actor_id="fleetops-console",
        )
        definition = _edit_definition()
        now = datetime.now(timezone.utc)
        await application.session_store.save_reusable_grant(ReusableGrant(
            grant_id="grant-revoke",
            actor_id="fleetops-console",
            session_id=turn.session_id,
            tool_name=definition.name,
            tool_schema_hash=definition.schema_hash,
            operation_family=definition.operation_family,
            workspace_root=str(workspace),
            path_scope=("test01.md",),
            machine_scope=(),
            identity_refs=(),
            effect_class="write",
            policy_version="fleetops-command-policy-v4-demo",
            config_revision=1,
            session_scope_revision=1,
            created_at=now,
            expires_at=now.replace(year=now.year + 1),
        ))
        await application.sessions.set_mode(
            session_id=turn.session_id,
            mode=SessionMode.FULL_AUTO,
            actor_id="fleetops-console",
            expected_revision=turn.revision,
        )
        snapshot = await application.session_store.export_session_snapshot(turn.session_id)
    finally:
        await application.close()

    assert snapshot is not None
    assert snapshot["reusable_grants"][0]["status"] == "revoked"
    assert snapshot["reusable_grants"][0]["revoked_at"] is not None


@pytest.mark.asyncio
async def test_persistent_run_records_tool_call_before_dispatch_and_settles_it(tmp_path):
    call = LLMToolCall(
        id="calculator-call",
        name="calculator_calculate_expression",
        arguments_json=json.dumps({"expression": "6 * 7"}),
    )
    llm = FakeLLM(
        (response(tool_calls=(call,)), response(text="42")),
        model_id="fake-model",
        capabilities=ModelCapabilities(True, False, False, None),
    )
    settings = FleetOpsSettings(
        workspace_root=tmp_path / "workspace",
        session_db_path=tmp_path / "sessions.sqlite3",
        artifact_root=tmp_path / "artifacts",
        credential_store_path=tmp_path / "credentials.json",
        audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl",
        trace_enabled=False,
        _env_file=None,
    )
    application = build_fleetops_application(llm, application_settings=settings)
    await application.start()
    try:
        turn = await application.sessions.start_session(
            query="calculate six times seven",
            environment_id="demo",
            actor_id="fleetops-console",
        )
        calls = await application.session_store.list_tool_calls(turn.session_id)
        messages = await application.session_store.list_messages(turn.session_id)
        run = await application.session_store.get_run(turn.run_id)
        session = await application.sessions.get_session(
            session_id=turn.session_id, actor_id="fleetops-console"
        )
        runs_before = await application.session_store.list_runs(turn.session_id)
        first_resume = await application.sessions.resume_session(
            session_id=turn.session_id, actor_id="fleetops-console"
        )
        second_resume = await application.sessions.resume_session(
            session_id=turn.session_id, actor_id="fleetops-console"
        )
        messages_after = await application.session_store.list_messages(turn.session_id)
        calls_after = await application.session_store.list_tool_calls(turn.session_id)
        runs_after = await application.session_store.list_runs(turn.session_id)
    finally:
        await application.close()

    assert len(calls) == 1
    assert calls[0].status is ToolCallStatus.SUCCEEDED
    assert calls[0].dispatch_phase.value == "receipt_committed"
    assert calls[0].operation_run_id == turn.run_id
    assert calls[0].started_at is not None
    assert calls[0].completed_at is not None
    assert calls[0].result is not None
    assert calls[0].result["status"] == "success"
    assert first_resume.replay == second_resume.replay
    assert {item.kind for item in first_resume.replay} == {
        "user", "assistant", "tool", "run_status"
    }
    assert len(messages_after) == len(messages)
    assert len(calls_after) == len(calls)
    assert len(runs_after) == len(runs_before)
    assert [message.role.value for message in messages] == [
        "user",
        "assistant",
        "tool",
        "assistant",
    ]
    assert [message.sequence for message in messages] == [1, 2, 3, 4]
    assert run is not None
    assert run.llm_calls == 2
    assert run.tool_calls == 1
    assert run.input_tokens == 6
    assert run.output_tokens == 4
    assert run.llm_latency_ms == 2
    assert session.run_ids == (turn.run_id,)
    assert session.usage.total_runs == 1
    assert session.usage.total_llm_calls == 2
    assert session.usage.total_tool_calls == 1
    assert session.usage.input_tokens == 6
    assert session.usage.output_tokens == 4
    assert session.usage.usage_complete is True
    assert session.usage.estimated_cost is None


@pytest.mark.asyncio
async def test_workspace_write_uses_exact_approval_without_task_plan(tmp_path):
    workspace = (tmp_path / "workspace").resolve()
    create_file = LLMToolCall(
        id="create-directly",
        name="create_file",
        arguments_json=json.dumps(
            {"path": "test01.md", "content": "created\n", "overwrite": False}
        ),
    )
    llm = ToolThenCompleteLLM(create_file)
    settings = FleetOpsSettings(
        workspace_root=workspace,
        session_db_path=tmp_path / "sessions.sqlite3",
        artifact_root=tmp_path / "artifacts",
        credential_store_path=tmp_path / "credentials.json",
        audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl",
        trace_enabled=False,
        _env_file=None,
    )
    application = build_fleetops_application(llm, application_settings=settings)
    await application.start()
    try:
        proposed = await application.sessions.start_session(
            query="create test01.md",
            environment_id="demo",
            actor_id="fleetops-console",
        )
        request = proposed.response.interaction_request
        assert proposed.response.status is FleetOpsResponseStatus.NEEDS_APPROVAL
        assert request is not None
        assert request.response_schema["properties"]["decision"]["enum"] == [
            "approve_once", "reject"
        ]
        turn = await application.sessions.reply_interaction(
            session_id=proposed.session_id,
            interaction_id=request.interaction_id,
            interaction_revision=request.record_revision,
            response={"decision": "approve_once"},
            prepared_action_hash=request.prepared_action_hash,
            actor_id="fleetops-console",
            expected_revision=proposed.revision,
        )
        calls = await application.session_store.list_tool_calls(turn.session_id)
        interactions = await application.session_store.list_interactions(turn.session_id)
        snapshot = await application.session_store.export_session_snapshot(turn.session_id)
    finally:
        await application.close()

    assert turn.response.status is FleetOpsResponseStatus.ANSWERED
    assert (workspace / "test01.md").read_text(encoding="utf-8") == "created\n"
    assert len(calls) == 1
    assert calls[0].status is ToolCallStatus.SUCCEEDED
    assert calls[0].prepared_action_id is not None
    assert len(interactions) == 1
    assert interactions[0].status.value == "approved"
    assert snapshot is not None and snapshot["legacy_task_plans"] == []
    assert "fleetops_present_plan" not in {
        tool.name for request in llm.requests for tool in request.tools
    }


@pytest.mark.asyncio
async def test_rejected_interaction_resumes_same_prepared_action_once_after_restart(tmp_path):
    workspace = (tmp_path / "workspace").resolve()
    workspace.mkdir(parents=True)
    payload = b"release\n"
    (workspace / "release.txt").write_bytes(payload)
    upload = LLMToolCall(
        id="upload-release",
        name="sftp_upload",
        arguments_json=json.dumps(
            {
                "target_ids": ["app-01"],
                "local_path": "release.txt",
                "remote_path": "/home/fleetops/release.txt",
                "expected_local_hash": hashlib.sha256(payload).hexdigest(),
                "overwrite": False,
            }
        ),
    )
    llm = ToolThenCompleteLLM(upload)
    settings = FleetOpsSettings(
        workspace_root=workspace,
        session_db_path=tmp_path / "sessions.sqlite3",
        artifact_root=tmp_path / "artifacts",
        credential_store_path=tmp_path / "credentials.json",
        audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl",
        trace_enabled=False,
        _env_file=None,
    )
    application = build_fleetops_application(llm, application_settings=settings)
    await application.start()
    try:
        proposed = await application.sessions.start_session(
            query="upload release.txt to app-01",
            environment_id="demo",
            actor_id="fleetops-console",
            machine_scope=("app-01",),
        )
        assert proposed.response.status is FleetOpsResponseStatus.NEEDS_APPROVAL
        request = proposed.response.interaction_request
        assert request is not None
        frozen = (await application.session_store.list_tool_calls(proposed.session_id))[0]
        assert frozen.status is ToolCallStatus.AWAITING_INTERACTION
        assert frozen.prepared_action_id == request.prepared_action_id
        assert frozen.prepared_action_hash == request.prepared_action_hash

        await application.close()
        application = build_fleetops_application(
            llm, application_settings=settings
        )
        await application.start()
        resumed = await application.sessions.resume_session(
            session_id=proposed.session_id, actor_id="fleetops-console"
        )
        assert resumed.metadata.phase == "awaiting_interaction"
        assert resumed.interaction_request == request
        recovered_calls = await application.session_store.list_tool_calls(
            proposed.session_id
        )
        recovered = recovered_calls[0]
        assert recovered.prepared_action_id == frozen.prepared_action_id
        assert recovered.prepared_action_hash == frozen.prepared_action_hash
        completed = await application.sessions.reply_interaction(
            session_id=proposed.session_id,
            interaction_id=request.interaction_id,
            interaction_revision=request.record_revision,
            response={"decision": "reject"},
            prepared_action_hash=request.prepared_action_hash,
            actor_id="fleetops-console",
            expected_revision=proposed.revision,
        )
        calls = await application.session_store.list_tool_calls(proposed.session_id)
        runs = await application.session_store.list_runs(proposed.session_id)
        with pytest.raises(SessionServiceError):
            await application.sessions.reply_interaction(
                session_id=proposed.session_id,
                interaction_id=request.interaction_id,
                interaction_revision=request.record_revision,
                response={"decision": "reject"},
                prepared_action_hash=request.prepared_action_hash,
                actor_id="fleetops-console",
                expected_revision=completed.revision,
            )
        runs_after_duplicate = await application.session_store.list_runs(proposed.session_id)
    finally:
        await application.close()

    assert completed.response.status is FleetOpsResponseStatus.UNABLE_TO_COMPLETE
    assert calls[0].status is ToolCallStatus.DENIED
    assert calls[0].dispatch_phase.value == "not_claimed"
    assert len(runs_after_duplicate) == len(runs) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failed_event", "authorization_status", "dispatch_phase"),
    (
        ("authorized", "active", "not_claimed"),
        ("started", "consumed", "claimed"),
    ),
)
async def test_approval_audit_failure_never_starts_adapter(
    tmp_path, failed_event, authorization_status, dispatch_phase
):
    workspace = (tmp_path / "workspace").resolve()
    workspace.mkdir(parents=True)
    payload = b"release\n"
    (workspace / "release.txt").write_bytes(payload)
    upload = LLMToolCall(
        id=f"upload-{failed_event}",
        name="sftp_upload",
        arguments_json=json.dumps(
            {
                "target_ids": ["app-01"],
                "local_path": "release.txt",
                "remote_path": "/home/fleetops/release.txt",
                "expected_local_hash": hashlib.sha256(payload).hexdigest(),
                "overwrite": False,
            }
        ),
    )
    llm = ToolThenCompleteLLM(upload)
    settings = FleetOpsSettings(
        workspace_root=workspace,
        session_db_path=tmp_path / "sessions.sqlite3",
        artifact_root=tmp_path / "artifacts",
        credential_store_path=tmp_path / "credentials.json",
        audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl",
        trace_enabled=False,
        _env_file=None,
    )
    application = build_fleetops_application(llm, application_settings=settings)
    await application.start()
    try:
        proposed = await application.sessions.start_session(
            query="upload release.txt to app-01",
            environment_id="demo",
            actor_id="fleetops-console",
            machine_scope=("app-01",),
        )
        request = proposed.response.interaction_request
        assert request is not None
        application.runtime.tools._audit = ToolAudit(
            MemoryAuditPort(fail_on_event=failed_event)
        )
        completed = await application.sessions.reply_interaction(
            session_id=proposed.session_id,
            interaction_id=request.interaction_id,
            interaction_revision=request.record_revision,
            response={"decision": "approve_once"},
            prepared_action_hash=request.prepared_action_hash,
            actor_id="fleetops-console",
            expected_revision=proposed.revision,
        )
        calls = await application.session_store.list_tool_calls(proposed.session_id)
        snapshot = await application.session_store.export_session_snapshot(
            proposed.session_id
        )
        with pytest.raises(SessionServiceError):
            await application.sessions.reply_interaction(
                session_id=proposed.session_id,
                interaction_id=request.interaction_id,
                interaction_revision=request.record_revision,
                response={"decision": "approve_once"},
                prepared_action_hash=request.prepared_action_hash,
                actor_id="fleetops-console",
                expected_revision=completed.revision,
            )
    finally:
        await application.close()

    assert calls[0].status is ToolCallStatus.FAILED
    assert calls[0].dispatch_phase.value == dispatch_phase
    assert calls[0].dispatch_phase.value != "adapter_started"
    assert calls[0].receipt_id is None
    assert snapshot is not None
    assert snapshot["authorizations"][0]["status"] == authorization_status


@pytest.mark.asyncio
async def test_startup_preserves_approved_unconsumed_interaction_for_same_call(tmp_path):
    workspace = (tmp_path / "workspace").resolve()
    workspace.mkdir(parents=True)
    payload = b"release\n"
    (workspace / "release.txt").write_bytes(payload)
    upload = LLMToolCall(
        id="upload-approved-before-consume",
        name="sftp_upload",
        arguments_json=json.dumps(
            {
                "target_ids": ["app-01"],
                "local_path": "release.txt",
                "remote_path": "/home/fleetops/release.txt",
                "expected_local_hash": hashlib.sha256(payload).hexdigest(),
                "overwrite": False,
            }
        ),
    )
    settings = FleetOpsSettings(
        workspace_root=workspace,
        session_db_path=tmp_path / "sessions.sqlite3",
        artifact_root=tmp_path / "artifacts",
        credential_store_path=tmp_path / "credentials.json",
        audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl",
        trace_enabled=False,
        _env_file=None,
    )
    llm = ToolThenCompleteLLM(upload)
    application = build_fleetops_application(llm, application_settings=settings)
    await application.start()
    try:
        proposed = await application.sessions.start_session(
            query="upload release.txt to app-01",
            environment_id="demo",
            actor_id="fleetops-console",
            machine_scope=("app-01",),
        )
        request = proposed.response.interaction_request
        assert request is not None
        decided = await application.sessions._interactions.reply(
            request.interaction_id,
            {"decision": "approve_once"},
            expected_record_revision=request.record_revision,
            actor_id="fleetops-console",
            session_id=proposed.session_id,
            prepared_action_hash=request.prepared_action_hash,
            now=datetime.now(timezone.utc),
        )
        assert decided.status.value == "approved"
        await application.close()

        application = build_fleetops_application(llm, application_settings=settings)
        await application.start()
        resumed = await application.sessions.resume_session(
            session_id=proposed.session_id, actor_id="fleetops-console"
        )
        calls = await application.session_store.list_tool_calls(proposed.session_id)
    finally:
        await application.close()

    assert resumed.interaction_request is not None
    assert resumed.interaction_request.status.value == "approved"
    assert calls[0].status is ToolCallStatus.AWAITING_INTERACTION
    assert calls[0].dispatch_phase.value == "not_claimed"


@pytest.mark.asyncio
async def test_restart_reuses_consumed_claim_without_second_authorization(tmp_path):
    class CancelOnStartedAudit:
        async def append(self, record):
            event = record.event.value if hasattr(record.event, "value") else record.event
            if event == "started":
                raise asyncio.CancelledError

    workspace = (tmp_path / "workspace").resolve()
    workspace.mkdir(parents=True)
    payload = b"release\n"
    (workspace / "release.txt").write_bytes(payload)
    upload = LLMToolCall(
        id="upload-consumed-claim",
        name="sftp_upload",
        arguments_json=json.dumps(
            {
                "target_ids": ["app-01"],
                "local_path": "release.txt",
                "remote_path": "/home/fleetops/release.txt",
                "expected_local_hash": hashlib.sha256(payload).hexdigest(),
                "overwrite": False,
            }
        ),
    )
    settings = FleetOpsSettings(
        workspace_root=workspace,
        session_db_path=tmp_path / "sessions.sqlite3",
        artifact_root=tmp_path / "artifacts",
        credential_store_path=tmp_path / "credentials.json",
        audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl",
        trace_enabled=False,
        _env_file=None,
    )
    llm = ToolThenCompleteLLM(upload)
    application = build_fleetops_application(llm, application_settings=settings)
    await application.start()
    try:
        proposed = await application.sessions.start_session(
            query="upload release.txt to app-01",
            environment_id="demo",
            actor_id="fleetops-console",
            machine_scope=("app-01",),
        )
        request = proposed.response.interaction_request
        assert request is not None
        application.runtime.tools._audit = ToolAudit(CancelOnStartedAudit())
        with pytest.raises(asyncio.CancelledError):
            await application.sessions.reply_interaction(
                session_id=proposed.session_id,
                interaction_id=request.interaction_id,
                interaction_revision=request.record_revision,
                response={"decision": "approve_once"},
                prepared_action_hash=request.prepared_action_hash,
                actor_id="fleetops-console",
                expected_revision=proposed.revision,
            )
        claimed = (await application.session_store.list_tool_calls(proposed.session_id))[0]
        assert claimed.status is ToolCallStatus.RUNNING
        assert claimed.dispatch_phase.value == "claimed"
        original_dispatch_token = claimed.dispatch_token
        await application.close()

        application = build_fleetops_application(llm, application_settings=settings)
        await application.start()
        resumed = await application.sessions.resume_session(
            session_id=proposed.session_id, actor_id="fleetops-console"
        )
        assert resumed.interaction_request is not None
        assert resumed.interaction_request.status.value == "approved"
        recovered = (await application.session_store.list_tool_calls(proposed.session_id))[0]
        assert recovered.status is ToolCallStatus.RUNNING
        assert recovered.dispatch_token == original_dispatch_token
        application.runtime.tools._audit = ToolAudit(
            MemoryAuditPort(fail_on_event="started")
        )
        metadata = await application.sessions.get_session(
            session_id=proposed.session_id, actor_id="fleetops-console"
        )
        completed = await application.sessions.reply_interaction(
            session_id=proposed.session_id,
            interaction_id=request.interaction_id,
            interaction_revision=request.record_revision,
            response={"decision": "approve_once"},
            prepared_action_hash=request.prepared_action_hash,
            actor_id="fleetops-console",
            expected_revision=metadata.revision,
        )
        final_call = (await application.session_store.list_tool_calls(proposed.session_id))[0]
        snapshot = await application.session_store.export_session_snapshot(
            proposed.session_id
        )
    finally:
        await application.close()

    assert completed.response.status is FleetOpsResponseStatus.UNABLE_TO_COMPLETE
    assert final_call.status is ToolCallStatus.FAILED
    assert final_call.dispatch_phase.value == "claimed"
    assert final_call.dispatch_token == original_dispatch_token
    assert final_call.error["code"] == "execution_started_audit_failed"
    assert snapshot is not None
    assert snapshot["authorizations"][0]["status"] == "consumed"


@pytest.mark.asyncio
async def test_session_approval_recovers_after_grant_persistence_before_dispatch(tmp_path):
    class CancelOnGrantStore:
        def __init__(self, store):
            self._store = store

        def __getattr__(self, name):
            return getattr(self._store, name)

        async def save_reusable_grant(self, grant):
            await self._store.save_reusable_grant(grant)
            raise asyncio.CancelledError

    workspace = (tmp_path / "workspace").resolve()
    workspace.mkdir(parents=True)
    create_file = LLMToolCall(
        id="create-before-dispatch",
        name="edit_file",
        arguments_json=json.dumps({
            "path": "test01.md",
            "old_text": "before\n",
            "new_text": "after\n",
            "expected_hash": hashlib.sha256(b"before\n").hexdigest(),
        }),
    )
    (workspace / "test01.md").write_bytes(b"before\n")
    llm = ToolThenCompleteLLM(create_file)
    settings = FleetOpsSettings(
        workspace_root=workspace,
        session_db_path=tmp_path / "sessions.sqlite3",
        artifact_root=tmp_path / "artifacts",
        credential_store_path=tmp_path / "credentials.json",
        audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl",
        trace_enabled=False,
        _env_file=None,
    )
    application = build_fleetops_application(llm, application_settings=settings)
    await application.start()
    try:
        proposed = await application.sessions.start_session(
            query="edit test01.md",
            environment_id="demo",
            actor_id="fleetops-console",
        )
        request = proposed.response.interaction_request
        assert request is not None
        application.runtime.tools._persistence = CancelOnGrantStore(
            application.session_store
        )
        with pytest.raises(asyncio.CancelledError):
            await application.sessions.reply_interaction(
                session_id=proposed.session_id,
                interaction_id=request.interaction_id,
                interaction_revision=request.record_revision,
                response={"decision": "approve_for_session"},
                prepared_action_hash=request.prepared_action_hash,
                actor_id="fleetops-console",
                expected_revision=proposed.revision,
            )
        await application.close()

        application = build_fleetops_application(llm, application_settings=settings)
        await application.start()
        metadata = await application.sessions.get_session(
            session_id=proposed.session_id, actor_id="fleetops-console"
        )
        completed = await application.sessions.reply_interaction(
            session_id=proposed.session_id,
            interaction_id=request.interaction_id,
            interaction_revision=request.record_revision,
            response={"decision": "approve_for_session"},
            prepared_action_hash=request.prepared_action_hash,
            actor_id="fleetops-console",
            expected_revision=metadata.revision,
        )
        snapshot = await application.session_store.export_session_snapshot(
            proposed.session_id
        )
    finally:
        await application.close()

    assert completed.response.status is FleetOpsResponseStatus.ANSWERED
    assert (workspace / "test01.md").read_bytes() == b"after\n"
    assert snapshot is not None
    assert len(snapshot["reusable_grants"]) == 1
    assert len(snapshot["authorizations"]) == 1
    assert snapshot["authorizations"][0]["status"] == "consumed"


@pytest.mark.asyncio
async def test_session_artifact_usage_export_and_correlated_cleanup(tmp_path):
    llm = FakeLLM(
        (response(text="done"),),
        model_id="fake-model",
        capabilities=ModelCapabilities(True, False, False, None),
    )
    settings = FleetOpsSettings(
        workspace_root=tmp_path / "workspace",
        session_db_path=tmp_path / "sessions.sqlite3",
        artifact_root=tmp_path / "artifacts",
        credential_store_path=tmp_path / "credentials.json",
        audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl",
        trace_enabled=False,
        _env_file=None,
    )
    application = build_fleetops_application(llm, application_settings=settings)
    await application.start()
    artifact_id = ""
    session_id = ""
    try:
        turn = await application.sessions.start_session(
            query="answer directly",
            environment_id="demo",
            actor_id="fleetops-console",
        )
        session_id = turn.session_id
        artifact = await application.artifacts.write(
            b"complete output\n",
            session_id=session_id,
            run_id=turn.run_id,
            tool_call_part_id=None,
            media_type="text/plain",
            redaction_class=RedactionClass.SANITIZED,
        )
        artifact_id = artifact.artifact_id
        usage = await application.sessions.get_storage_usage(
            session_id=session_id, actor_id="fleetops-console"
        )
        exported = await application.sessions.export_session(
            session_id=session_id,
            actor_id="fleetops-console",
            destination=tmp_path / "exports",
        )
        indexed = await application.session_store.list_artifacts(session_id)

        assert usage.run_count == 1
        assert usage.message_count == 2
        assert usage.artifact_count == 1
        assert usage.artifact_bytes == len(b"complete output\n")
        assert indexed == (artifact,)
        assert json.loads(exported.read_text(encoding="utf-8"))["session"][
            "session_id"
        ] == session_id
        assert (exported.parent / "artifacts" / "manifest.json").is_file()

        removed = await application.sessions.cleanup_session_data(
            session_id=session_id,
            actor_id="fleetops-console",
            expected_revision=turn.revision,
        )
        assert removed == usage
        assert await application.session_store.get_session(session_id) is None
        assert await application.artifacts.metadata(artifact_id) is None
    finally:
        await application.close()


@pytest.mark.asyncio
async def test_successful_history_compaction_is_appended_with_coverage(tmp_path):
    llm = FakeLLM(
        (
            response(text="x" * 85_000),
            plain_response("## Objective\n- continue the session"),
            response(text="done"),
            response(text="continued after restart"),
        ),
        model_id="fake-model",
        capabilities=ModelCapabilities(True, False, False, 24_000),
    )
    settings = FleetOpsSettings(
        workspace_root=tmp_path / "workspace",
        session_db_path=tmp_path / "sessions.sqlite3",
        artifact_root=tmp_path / "artifacts",
        credential_store_path=tmp_path / "credentials.json",
        audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl",
        trace_enabled=False,
        _env_file=None,
    )
    application = build_fleetops_application(
        llm,
        application_settings=settings,
        context_settings=ContextSettings(
            max_tokens=6000,
            compaction_output_tokens=1024,
            _env_file=None,
        ),
    )
    await application.start()
    try:
        first = await application.sessions.start_session(
            query="first", environment_id="demo", actor_id="fleetops-console"
        )
        await application.sessions.submit_message(
            session_id=first.session_id,
            user_input="second",
            actor_id="fleetops-console",
            expected_revision=first.revision,
        )
        messages = await application.session_store.list_messages(first.session_id)
    finally:
        await application.close()

    compacted = tuple(
        item for item in messages if item.kind is MessageKind.COMPACTION
    )
    assert len(compacted) == 1
    assert compacted[0].coverage_start_message_id is not None
    assert compacted[0].coverage_end_message_id is not None
    assert compacted[0].tail_start_message_id is not None
    assert compacted[0].protocol["strategy"] == "llm_structured_summary_v1"
    assert llm.requests[1].tool_choice == "none"
    assert "## Objective" in (llm.requests[1].messages[0].content or "")
    assert "session_scope=" in (llm.requests[1].messages[0].content or "")

    resumed_application = build_fleetops_application(
        llm,
        application_settings=settings,
        context_settings=ContextSettings(
            max_tokens=6000,
            compaction_output_tokens=1024,
            _env_file=None,
        ),
    )
    await resumed_application.start()
    try:
        metadata = await resumed_application.sessions.get_session(
            session_id=first.session_id, actor_id="fleetops-console"
        )
        resumed = await resumed_application.sessions.submit_message(
            session_id=first.session_id,
            user_input="continue after restart",
            actor_id="fleetops-console",
            expected_revision=metadata.revision,
        )
    finally:
        await resumed_application.close()

    assert resumed.response.answer == "continued after restart"
    restored_request = llm.requests[3]
    restored_summary = next(
        item
        for item in restored_request.messages
        if item.role is LLMRole.SYSTEM
        and "## Objective\n- continue the session" in (item.content or "")
    )
    assert restored_summary.role is LLMRole.SYSTEM
    assert all("x" * 100 not in (item.content or "") for item in restored_request.messages)
