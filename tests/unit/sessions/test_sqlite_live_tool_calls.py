from __future__ import annotations

import json

import pytest

from fleetops.agents.fleetops.tool_calls import ToolCallStatus
from fleetops.agents.fleetops.plan import TaskPlanDecision
from fleetops.agents.fleetops.session_store import MessageKind
from fleetops.agents.fleetops.schemas import FleetOpsResponseStatus
from fleetops.agents.fleetops.permission import FleetOpsSessionToolAuthorizer
from fleetops.tools.core.types import SessionAuthorizationDecision
from fleetops.bootstrap.application import build_fleetops_application
from fleetops.config.application import FleetOpsSettings
from fleetops.config.context import ContextSettings
from fleetops.llm.types import (
    FinishReason,
    LLMResponse,
    LLMToolCall,
    ModelCapabilities,
    TokenUsage,
)
from fleetops.testing.fake_llm import FakeLLM
from fleetops.application.ports.artifact import RedactionClass


def response(
    *, text: str | None = None, tool_calls: tuple[LLMToolCall, ...] = ()
) -> LLMResponse:
    return LLMResponse(
        text=text,
        tool_calls=tool_calls,
        usage=TokenUsage(input_tokens=3, output_tokens=2, total_tokens=5),
        finish_reason=(FinishReason.TOOL_CALLS if tool_calls else FinishReason.STOP),
        model="fake-model",
        latency_ms=1,
    )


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
            actor_id="operator",
        )
        calls = await application.session_store.list_tool_calls(turn.session_id)
        messages = await application.session_store.list_messages(turn.session_id)
        run = await application.session_store.get_run(turn.run_id)
        session = await application.sessions.get_session(
            session_id=turn.session_id, actor_id="operator"
        )
        runs_before = await application.session_store.list_runs(turn.session_id)
        first_resume = await application.sessions.resume_session(
            session_id=turn.session_id, actor_id="operator"
        )
        second_resume = await application.sessions.resume_session(
            session_id=turn.session_id, actor_id="operator"
        )
        messages_after = await application.session_store.list_messages(turn.session_id)
        calls_after = await application.session_store.list_tool_calls(turn.session_id)
        runs_after = await application.session_store.list_runs(turn.session_id)
    finally:
        await application.close()

    assert len(calls) == 1
    assert calls[0].status is ToolCallStatus.COMPLETED
    assert calls[0].dispatch_started is True
    assert calls[0].operation_run_id == turn.run_id
    assert calls[0].started_at is not None
    assert calls[0].completed_at is not None
    assert calls[0].result is not None
    assert calls[0].result["status"] == "success"
    assert first_resume.replay == second_resume.replay
    assert {item.kind for item in first_resume.replay} == {"user", "assistant", "tool"}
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
    assert session.usage.estimated_cost is None


@pytest.mark.asyncio
async def test_write_before_task_plan_returns_typed_replan_error(tmp_path):
    workspace = (tmp_path / "workspace").resolve()
    create_file = LLMToolCall(
        id="create-before-plan",
        name="create_file",
        arguments_json=json.dumps(
            {"path": "test01.md", "content": "", "overwrite": False}
        ),
    )
    present_plan = LLMToolCall(
        id="present-recovery-plan",
        name="fleetops_present_plan",
        arguments_json=json.dumps(
            {
                "goal": "create test01.md",
                "revision": 1,
                "steps": [
                    {
                        "step_id": "create-test01",
                        "title": "Create test01.md",
                        "operation_family": "workspace.create",
                        "files": ["test01.md"],
                        "machine_ids": [],
                        "effect_class": "write",
                        "verification": "read test01.md",
                        "requires_effect_approval": False,
                    }
                ],
            }
        ),
    )
    llm = FakeLLM(
        (
            response(tool_calls=(create_file,)),
            response(tool_calls=(present_plan,)),
        ),
        model_id="fake-model",
        capabilities=ModelCapabilities(True, False, False, None),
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
    application = build_fleetops_application(llm, application_settings=settings)
    await application.start()
    try:
        turn = await application.sessions.start_session(
            query="create test01.md",
            environment_id="demo",
            actor_id="operator",
        )
        plan = turn.response.task_plan
        assert plan is not None
        pending = next(
            item
            for item in await application.session_store.list_tool_calls(
                turn.session_id
            )
            if item.source_call_id == create_file.id
        )
        assert pending.status is ToolCallStatus.PENDING
        assert pending.task_plan_id == plan.plan_id
        await application.sessions.decide_task_plan(
            session_id=turn.session_id,
            plan_revision=plan.revision,
            decision=TaskPlanDecision.DISCUSS,
            actor_id="operator",
            expected_revision=turn.revision,
        )
        interrupted = next(
            item
            for item in await application.session_store.list_tool_calls(
                turn.session_id
            )
            if item.source_call_id == create_file.id
        )
    finally:
        await application.close()

    assert turn.response.status is FleetOpsResponseStatus.NEEDS_PLAN_APPROVAL
    first = turn.response.capability_observations[0]
    assert first.error is not None
    assert first.error.code == "task_plan_revision_required"
    assert first.error.code != "policy_evaluation_failed"
    assert llm.requests[1].tool_choice == "auto"
    assert [tool.name for tool in llm.requests[1].tools] == [
        "fleetops_present_plan"
    ]
    assert interrupted.status is ToolCallStatus.INTERRUPTED
    assert interrupted.error is not None
    assert interrupted.error["code"] == "task_plan_not_approved"


@pytest.mark.asyncio
async def test_default_mode_resumes_the_persisted_action_plan_after_approval(tmp_path):
    workspace = (tmp_path / "workspace").resolve()
    present_plan = LLMToolCall(
        id="present-plan",
        name="fleetops_present_plan",
        arguments_json=json.dumps(
            {
                "goal": "create answer.txt",
                "revision": 1,
                "steps": [
                    {
                        "step_id": "create-answer",
                        "title": "Create answer file",
                        "operation_family": "workspace.create",
                        "files": ["answer.txt"],
                        "machine_ids": [],
                        "effect_class": "write",
                        "verification": "read answer.txt",
                        "requires_effect_approval": True,
                    }
                ],
            }
        ),
    )
    create_file = LLMToolCall(
        id="create-answer",
        name="create_file",
        arguments_json=json.dumps(
            {"path": "answer.txt", "content": "42\n", "overwrite": False}
        ),
    )
    llm = FakeLLM(
        (
            response(tool_calls=(create_file,)),
            response(tool_calls=(present_plan,)),
            response(text="created answer.txt"),
        ),
        model_id="fake-model",
        capabilities=ModelCapabilities(True, False, False, None),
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
    application = build_fleetops_application(llm, application_settings=settings)
    await application.start()
    try:
        proposed = await application.sessions.start_session(
            query="create answer.txt",
            environment_id="demo",
            actor_id="operator",
        )
        assert proposed.response.status is FleetOpsResponseStatus.NEEDS_PLAN_APPROVAL
        task_plan = proposed.response.task_plan
        assert task_plan is not None
        proposed_calls = await application.session_store.list_tool_calls(
            proposed.session_id
        )
        frozen = next(
            item for item in proposed_calls
            if item.source_call_id == create_file.id
        )
        assert frozen.status is ToolCallStatus.PENDING
        assert frozen.task_plan_id == task_plan.plan_id
        assert frozen.task_plan_revision == task_plan.revision
        requests_before_approval = len(llm.requests)
        awaiting_effect = await application.sessions.approve_task_plan(
            session_id=proposed.session_id,
            plan_revision=task_plan.revision,
            actor_id="operator",
            expected_revision=proposed.revision,
        )
        assert len(llm.requests) == requests_before_approval
        assert llm.requests[1].tool_choice == "auto"
        assert [tool.name for tool in llm.requests[1].tools] == [
            "fleetops_present_plan"
        ]
        assert awaiting_effect.response.status is FleetOpsResponseStatus.NEEDS_APPROVAL
        request = awaiting_effect.response.approval_request
        assert request is not None
        registration = application.runtime.registry.resolve("create_file")
        assert registration is not None
        assert await FleetOpsSessionToolAuthorizer(
            application.session_store
        ).authorize(
            registration.definition,
            {"path": "answer.txt", "content": "42\n", "overwrite": False},
            (),
            session_id=proposed.session_id,
            workspace_root=str(workspace),
        ) is SessionAuthorizationDecision.ASK

        await application.close()
        application = build_fleetops_application(
            llm, application_settings=settings
        )
        await application.start()
        resumed = await application.sessions.resume_session(
            session_id=proposed.session_id, actor_id="operator"
        )
        assert resumed.metadata.phase == "awaiting_effect_approval"
        assert resumed.approval_request is not None
        assert resumed.approval_request.plan == request.plan
        recovered_calls = await application.session_store.list_tool_calls(
            proposed.session_id
        )
        create_call = next(
            item for item in recovered_calls
            if item.source_call_id == "create-answer"
        )
        assert create_call.status is ToolCallStatus.PENDING
        assert create_call.action_plan_id == request.plan.plan_id
        persisted = (
            await application.session_store.get_action_plan_approval_state(
                proposed.session_id, request.plan.plan_id
            )
        )
        assert persisted is not None
        assert persisted.status == "pending"

        completed = await application.sessions.approve_action(
            session_id=proposed.session_id,
            plan_id=request.plan.plan_id,
            action_plan_hash=request.plan.action_plan_hash,
            actor_id="operator",
            expected_revision=awaiting_effect.revision,
        )
        calls = await application.session_store.list_tool_calls(proposed.session_id)
    finally:
        await application.close()

    assert completed.response.status is FleetOpsResponseStatus.ANSWERED
    assert (workspace / "answer.txt").read_text(encoding="utf-8") == "42\n"
    create_call = next(item for item in calls if item.source_call_id == "create-answer")
    assert create_call.status is ToolCallStatus.COMPLETED
    assert create_call.operation_run_id == completed.run_id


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
            actor_id="operator",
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
            session_id=session_id, actor_id="operator"
        )
        exported = await application.sessions.export_session(
            session_id=session_id,
            actor_id="operator",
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
            actor_id="operator",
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
            response(text="## Objective\n- continue the session"),
            response(text="done"),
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
            query="first", environment_id="demo", actor_id="operator"
        )
        await application.sessions.submit_message(
            session_id=first.session_id,
            user_input="second",
            actor_id="operator",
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
