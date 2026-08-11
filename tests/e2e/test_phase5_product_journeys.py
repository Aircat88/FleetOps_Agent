from __future__ import annotations

import json

import pytest

from fleetops.agents.fleetops.schemas import FleetOpsResponseStatus
from fleetops.agents.fleetops.session_store import SessionMode
from fleetops.bootstrap.application import build_fleetops_application
from fleetops.config.application import FleetOpsSettings
from fleetops.llm.types import (
    FinishReason,
    LLMResponse,
    LLMToolCall,
    ModelCapabilities,
    TokenUsage,
)
from fleetops.testing.fake_llm import FakeLLM


def _response(
    *, text: str | None = None, calls: tuple[LLMToolCall, ...] = ()
) -> LLMResponse:
    return LLMResponse(
        text=text,
        tool_calls=calls,
        usage=TokenUsage(input_tokens=4, output_tokens=3),
        finish_reason=FinishReason.TOOL_CALLS if calls else FinishReason.STOP,
        model="fake-model",
        latency_ms=1,
    )


def _settings(tmp_path) -> FleetOpsSettings:
    return FleetOpsSettings(
        workspace_root=tmp_path / "workspace",
        session_db_path=tmp_path / "sessions.sqlite3",
        artifact_root=tmp_path / "artifacts",
        credential_store_path=tmp_path / "credentials.json",
        audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl",
        trace_enabled=False,
        _env_file=None,
    )


@pytest.mark.asyncio
async def test_direct_question_uses_persistent_product_session(tmp_path):
    application = build_fleetops_application(
        FakeLLM(
            (_response(text="The answer is 42."),),
            model_id="fake-model",
            capabilities=ModelCapabilities(True, False, False, None),
        ),
        application_settings=_settings(tmp_path),
    )
    await application.start()
    try:
        turn = await application.sessions.start_session(
            query="What is the answer?",
            environment_id="demo",
            actor_id="operator",
        )
        messages = await application.session_store.list_messages(turn.session_id)
    finally:
        await application.close()

    assert turn.response.status is FleetOpsResponseStatus.ANSWERED
    assert turn.response.answer == "The answer is 42."
    assert [item.role.value for item in messages] == ["user", "assistant"]


@pytest.mark.asyncio
async def test_full_auto_coding_executes_only_the_frozen_workspace_plan(tmp_path):
    workspace = (tmp_path / "workspace").resolve()
    present = LLMToolCall(
        id="plan",
        name="fleetops_present_plan",
        arguments_json=json.dumps(
            {
                "goal": "create result.txt",
                "revision": 1,
                "steps": [
                    {
                        "step_id": "create-result",
                        "title": "Create result",
                        "operation_family": "create_file",
                        "files": ["result.txt"],
                        "machine_ids": [],
                        "effect_class": "write",
                        "verification": "read result.txt",
                        "requires_effect_approval": True,
                    }
                ],
            }
        ),
    )
    create = LLMToolCall(
        id="create-result",
        name="create_file",
        arguments_json=json.dumps(
            {"path": "result.txt", "content": "phase5\n", "overwrite": False}
        ),
    )
    application = build_fleetops_application(
        FakeLLM(
            (
                _response(calls=(create,)),
                _response(calls=(present,)),
                _response(text="Created and verified result.txt."),
            ),
            model_id="fake-model",
            capabilities=ModelCapabilities(True, False, False, None),
        ),
        application_settings=_settings(tmp_path),
    )
    await application.start()
    try:
        turn = await application.sessions.start_session(
            query="create result.txt",
            environment_id="demo",
            actor_id="operator",
            mode=SessionMode.FULL_AUTO,
        )
        calls = await application.session_store.list_tool_calls(turn.session_id)
        plan = await application.session_store.get_task_plan(turn.session_id)
    finally:
        await application.close()

    assert turn.response.status is FleetOpsResponseStatus.ANSWERED
    assert (workspace / "result.txt").read_text(encoding="utf-8") == "phase5\n"
    assert [item.status.value for item in calls] == ["completed", "completed"]
    frozen = next(item for item in calls if item.source_call_id == create.id)
    assert plan is not None
    assert frozen.task_plan_id == plan.plan_id
    assert frozen.task_plan_revision == plan.revision
    assert plan.workspace_root == str(workspace)
    assert plan.machine_scope == ()
    assert turn.response.change_ledger.files == ("result.txt",)
    assert turn.response.change_ledger.lines_added == 1
