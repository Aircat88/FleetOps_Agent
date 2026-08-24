from __future__ import annotations

from collections.abc import AsyncIterator
import hashlib
import json

import pytest

from fleetops.agents.fleetops.tool_calls import DispatchPhase, ToolCallStatus
from fleetops.bootstrap.application import build_fleetops_application
from fleetops.config.application import FleetOpsSettings
from fleetops.llm.events import LLMStreamEvent
from fleetops.llm.types import (
    FinishReason,
    LLMRequest,
    LLMResponse,
    LLMRole,
    LLMToolCall,
    ModelCapabilities,
    TokenUsage,
)
from fleetops.testing.fake_llm import response_events
from tests.fixtures.projects import create_project


class AppendThenCompleteLLM:
    model_id = "fake-model"
    capabilities = ModelCapabilities(True, False, True, 128_000)

    def __init__(self, expected_hash: str) -> None:
        self.expected_hash = expected_hash
        self.requests: list[LLMRequest] = []

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMStreamEvent]:
        self.requests.append(request)
        if len(self.requests) == 1:
            response = _response(LLMToolCall(
                id="append-file",
                name="edit_file",
                arguments_json=json.dumps({
                    "path": "test01.md",
                    "old_text": "Existing line.\n",
                    "new_text": "Existing line.\nAppended content.\n",
                    "expected_hash": self.expected_hash,
                }),
            ))
        else:
            tool_message = next(
                item for item in reversed(request.messages) if item.role is LLMRole.TOOL
            )
            payload = json.loads(tool_message.content or "{}")
            governance = payload["data"]["_fleetops"]
            response = _response(LLMToolCall(
                id="complete-append",
                name="fleetops_submit_completion",
                arguments_json=json.dumps({
                    "outcome": "success",
                    "answer": "Content appended successfully.",
                    "claimed_action_ids": [governance["prepared_action_id"]],
                    "evidence_refs": payload["evidence_refs"],
                }),
            ))
        for event in response_events(response):
            yield event


class TwoAppendsLLM:
    model_id = "fake-model"
    capabilities = ModelCapabilities(True, False, True, 128_000)

    def __init__(self, first_hash: str, second_hash: str) -> None:
        self.first_hash = first_hash
        self.second_hash = second_hash
        self.requests: list[LLMRequest] = []

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMStreamEvent]:
        self.requests.append(request)
        call_number = len(self.requests)
        if call_number == 1:
            call = LLMToolCall(
                id="append-first",
                name="edit_file",
                arguments_json=json.dumps({
                    "path": "test01.md",
                    "old_text": "Existing line.\n",
                    "new_text": "Existing line.\nFirst append.\n",
                    "expected_hash": self.first_hash,
                }),
            )
        elif call_number == 2:
            tool_message = next(
                item for item in reversed(request.messages) if item.role is LLMRole.TOOL
            )
            payload = json.loads(tool_message.content or "{}")
            governance = payload["data"]["_fleetops"]
            call = LLMToolCall(
                id="complete-first",
                name="fleetops_submit_completion",
                arguments_json=json.dumps({
                    "outcome": "success",
                    "answer": "First append completed.",
                    "claimed_action_ids": [governance["prepared_action_id"]],
                    "evidence_refs": payload["evidence_refs"],
                }),
            )
        elif call_number == 3:
            call = LLMToolCall(
                id="append-second",
                name="edit_file",
                arguments_json=json.dumps({
                    "path": "test01.md",
                    "old_text": "Existing line.\nFirst append.\n",
                    "new_text": "Existing line.\nFirst append.\nSecond append.\n",
                    "expected_hash": self.second_hash,
                }),
            )
        else:
            tool_message = next(
                item for item in reversed(request.messages) if item.role is LLMRole.TOOL
            )
            payload = json.loads(tool_message.content or "{}")
            governance = payload["data"]["_fleetops"]
            call = LLMToolCall(
                id="complete-second",
                name="fleetops_submit_completion",
                arguments_json=json.dumps({
                    "outcome": "success",
                    "answer": "Second append completed.",
                    "claimed_action_ids": [governance["prepared_action_id"]],
                    "evidence_refs": payload["evidence_refs"],
                }),
            )
        for event in response_events(_response(call)):
            yield event


def _response(call: LLMToolCall) -> LLMResponse:
    return LLMResponse(
        tool_calls=(call,),
        usage=TokenUsage(input_tokens=3, output_tokens=2, total_tokens=5),
        finish_reason=FinishReason.TOOL_CALLS,
        model="fake-model",
        latency_ms=1,
    )


async def _start_session(application, **values):
    project = await create_project(application, actor_id=values["actor_id"])
    return await application.sessions.start_session(project_id=project.project_id, **values)


@pytest.mark.asyncio
async def test_append_file_uses_one_prepared_action_without_plan_revision(tmp_path):
    class ParserMustNotRunAfterApproval:
        def build(self, **_kwargs):
            raise AssertionError("approval resume reparsed model arguments")

    workspace = (tmp_path / "workspace").resolve()
    workspace.mkdir()
    original = b"Existing line.\n"
    (workspace / "test01.md").write_bytes(original)
    llm = AppendThenCompleteLLM(hashlib.sha256(original).hexdigest())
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
        proposed = await _start_session(application,
            query="Append content to test01.md.",
            environment_id="demo",
            actor_id="fleetops-console",
        )
        request = proposed.response.interaction_request
        assert request is not None
        application.runtime.tools._permission_requests = ParserMustNotRunAfterApproval()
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
        facts = await application.session_store.list_verification_facts(turn.session_id)
        snapshot = await application.session_store.export_session_snapshot(turn.session_id)
    finally:
        await application.close()

    assert (workspace / "test01.md").read_bytes() == (
        b"Existing line.\nAppended content.\n"
    )
    assert len(calls) == 1
    call = calls[0]
    assert call.tool_name == "edit_file"
    assert call.status is ToolCallStatus.SUCCEEDED
    assert call.dispatch_phase is DispatchPhase.RECEIPT_COMMITTED
    assert call.prepared_action_id is not None
    assert call.receipt_id is not None
    assert call.verification_fact_ids == (facts[0].fact_id,)
    assert facts[0].prepared_action_id == call.prepared_action_id
    assert facts[0].prepared_action_hash == call.prepared_action_hash
    assert facts[0].disposition.value == "passed"
    assert snapshot is not None
    assert snapshot["legacy_task_plans"] == []
    assert len(snapshot["prepared_actions"]) == 1
    assert len(snapshot["receipts"]) == 1
    assert len(snapshot["verification_facts"]) == 1
    assert len(snapshot["authorizations"]) == 1
    assert snapshot["authorizations"][0]["status"] == "consumed"
    assert "revision" not in next(
        tool.input_schema["properties"]
        for tool in llm.requests[0].tools if tool.name == "edit_file"
    )
    assert "fleetops_present_plan" not in {tool.name for tool in llm.requests[0].tools}


@pytest.mark.asyncio
async def test_session_grant_reauthorizes_only_new_exact_prepared_actions(tmp_path):
    workspace = (tmp_path / "workspace").resolve()
    workspace.mkdir()
    original = b"Existing line.\n"
    first = b"Existing line.\nFirst append.\n"
    (workspace / "test01.md").write_bytes(original)
    llm = TwoAppendsLLM(
        hashlib.sha256(original).hexdigest(),
        hashlib.sha256(first).hexdigest(),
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
        proposed = await _start_session(application,
            query="Append the first line.",
            environment_id="demo",
            actor_id="fleetops-console",
        )
        request = proposed.response.interaction_request
        assert request is not None
        assert request.response_schema["properties"]["decision"]["enum"] == [
            "approve_once", "approve_for_session", "reject"
        ]
        first_turn = await application.sessions.reply_interaction(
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
        second_turn = await application.sessions.submit_message(
            session_id=proposed.session_id,
            user_input="Append the second line.",
            actor_id="fleetops-console",
            expected_revision=first_turn.revision,
        )
        calls = await application.session_store.list_tool_calls(proposed.session_id)
        snapshot = await application.session_store.export_session_snapshot(
            proposed.session_id
        )
    finally:
        await application.close()

    effect_calls = tuple(call for call in calls if call.tool_name == "edit_file")
    assert second_turn.response.status.value == "answered"
    assert (workspace / "test01.md").read_bytes() == (
        b"Existing line.\nFirst append.\nSecond append.\n"
    )
    assert len(effect_calls) == 2
    assert effect_calls[0].prepared_action_id != effect_calls[1].prepared_action_id
    assert effect_calls[0].prepared_action_hash != effect_calls[1].prepared_action_hash
    assert effect_calls[0].authorization_id is not None
    assert effect_calls[0].grant_id is None
    assert effect_calls[1].authorization_id is None
    assert effect_calls[1].grant_id is not None
    assert snapshot is not None
    assert len(snapshot["authorizations"]) == 1
    assert snapshot["authorizations"][0]["status"] == "consumed"
    assert len(snapshot["reusable_grants"]) == 1
