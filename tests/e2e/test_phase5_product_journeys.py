from __future__ import annotations

from collections.abc import AsyncIterator
import json

import pytest

from fleetops.agents.fleetops.schemas import FleetOpsResponseStatus
from fleetops.agents.fleetops.session_store import SessionMode
from fleetops.bootstrap.application import build_fleetops_application
from fleetops.config.application import FleetOpsSettings
from fleetops.llm.types import (
    FinishReason,
    LLMResponse,
    LLMRequest,
    LLMRole,
    LLMToolCall,
    ModelCapabilities,
    TokenUsage,
)
from fleetops.llm.events import LLMStreamEvent
from fleetops.testing.fake_llm import FakeLLM, response_events
from tests.fixtures.projects import create_project


def _response(
    *, text: str | None = None, calls: tuple[LLMToolCall, ...] = ()
) -> LLMResponse:
    if text is not None and not calls:
        calls = (LLMToolCall(
            id=f"completion-{abs(hash(text))}",
            name="fleetops_submit_completion",
            arguments_json=json.dumps({"outcome": "success", "answer": text}),
        ),)
    return LLMResponse(
        text=text,
        tool_calls=calls,
        usage=TokenUsage(input_tokens=4, output_tokens=3),
        finish_reason=FinishReason.TOOL_CALLS if calls else FinishReason.STOP,
        model="fake-model",
        latency_ms=1,
    )


class CreateThenCompleteLLM:
    model_id = "fake-model"
    capabilities = ModelCapabilities(True, False, True, 128_000)

    def __init__(self, call: LLMToolCall) -> None:
        self.call = call
        self.requests: list[LLMRequest] = []

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMStreamEvent]:
        self.requests.append(request)
        if len(self.requests) == 1:
            current = _response(calls=(self.call,))
        else:
            message = next(
                item for item in reversed(request.messages)
                if item.role is LLMRole.TOOL
            )
            payload = json.loads(message.content or "{}")
            governance = payload["data"]["_fleetops"]
            current = _response(calls=(LLMToolCall(
                id="complete-create",
                name="fleetops_submit_completion",
                arguments_json=json.dumps({
                    "outcome": "success",
                    "answer": "Created and verified result.txt.",
                    "claimed_action_ids": [governance["prepared_action_id"]],
                    "evidence_refs": payload["evidence_refs"],
                }),
            ),))
        for event in response_events(current):
            yield event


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
            capabilities=ModelCapabilities(True, False, False, 128_000),
        ),
        application_settings=_settings(tmp_path),
    )
    await application.start()
    try:
        project = await create_project(application, actor_id="operator")
        turn = await application.sessions.start_session(
            query="What is the answer?",
            environment_id="demo",
            actor_id="operator",
            project_id=project.project_id,
        )
        messages = await application.session_store.list_messages(turn.session_id)
    finally:
        await application.close()

    assert turn.response.status is FleetOpsResponseStatus.ANSWERED
    assert turn.response.answer == "The answer is 42."
    assert [item.role.value for item in messages] == ["user", "assistant"]


@pytest.mark.asyncio
async def test_full_auto_coding_executes_one_frozen_prepared_action(tmp_path):
    workspace = (tmp_path / "workspace").resolve()
    create = LLMToolCall(
        id="create-result",
        name="create_file",
        arguments_json=json.dumps(
            {"path": "result.txt", "content": "phase5\n", "overwrite": False}
        ),
    )
    application = build_fleetops_application(
        CreateThenCompleteLLM(create),
        application_settings=_settings(tmp_path),
    )
    await application.start()
    try:
        project = await create_project(application, actor_id="fleetops-console")
        turn = await application.sessions.start_session(
            query="create result.txt",
            environment_id="demo",
            actor_id="fleetops-console",
            project_id=project.project_id,
            mode=SessionMode.FULL_AUTO,
        )
        calls = await application.session_store.list_tool_calls(turn.session_id)
        snapshot = await application.session_store.export_session_snapshot(turn.session_id)
    finally:
        await application.close()

    assert turn.response.status is FleetOpsResponseStatus.ANSWERED
    assert (workspace / "result.txt").read_text(encoding="utf-8") == "phase5\n"
    assert [item.status.value for item in calls] == ["succeeded"]
    frozen = calls[0]
    assert frozen.prepared_action_id is not None
    assert frozen.prepared_action_hash is not None
    assert snapshot is not None
    assert len(snapshot["prepared_actions"]) == 1
    assert snapshot["legacy_task_plans"] == []
    assert turn.response.change_ledger.files == ("result.txt",)
    assert turn.response.change_ledger.lines_added == 1
