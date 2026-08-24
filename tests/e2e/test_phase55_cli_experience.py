from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from io import StringIO

import pytest

from fleetops.agent_runtime.events import CompositeEventSink
from fleetops.agent_runtime.workflow.node import NodeContext
from fleetops.agents.fleetops.session_store import RunStatus, SessionStatus
from fleetops.bootstrap.application import build_fleetops_application
from fleetops.config.application import FleetOpsSettings
from fleetops.console.display import ConsoleIO, ConsoleProductEventSink
from fleetops.interfaces.events import RuntimeProductEventProjector
from fleetops.llm.events import (
    response_finish,
    response_start,
    text_delta,
    text_end,
    text_start,
)
from fleetops.llm.types import (
    FinishReason,
    LLMMessage,
    LLMRequest,
    LLMResponse,
    LLMToolCall,
    LLMRole,
    ModelCapabilities,
    TokenUsage,
)
from fleetops.testing.fake_event_sink import MemoryEventSink
from fleetops.testing.fake_llm import FakeLLM
from fleetops.testing.fake_llm import response_events
from tests.conftest import make_context
from tests.fixtures.projects import create_project


class GatedStream:
    model_id = "fake-model"
    capabilities = ModelCapabilities(False, False, True, None)

    def __init__(self) -> None:
        self.first_delta = asyncio.Event()
        self.release = asyncio.Event()

    async def stream(self, _request):
        yield response_start("response-1", self.model_id, datetime.now(timezone.utc))
        yield text_start("text-0")
        yield text_delta("text-0", "实时")
        self.first_delta.set()
        await self.release.wait()
        yield text_delta("text-0", "完成")
        yield text_end("text-0")
        yield response_finish(
            FinishReason.STOP,
            TokenUsage(input_tokens=2, output_tokens=2),
            5,
        )


class CancelThenRespondLLM:
    model_id = "fake-model"
    capabilities = ModelCapabilities(True, False, True, 128_000)

    def __init__(self) -> None:
        self.first_started = asyncio.Event()
        self.requests: list[LLMRequest] = []

    async def stream(self, request):
        self.requests.append(request)
        if len(self.requests) == 1:
            self.first_started.set()
            await asyncio.Event().wait()
            return
        response = LLMResponse(
            tool_calls=(LLMToolCall(
                id="complete-after-cancel",
                name="fleetops_submit_completion",
                arguments_json='{"outcome":"success","answer":"SESSION_CONTINUES"}',
            ),),
            usage=TokenUsage(input_tokens=2, output_tokens=1),
            finish_reason=FinishReason.TOOL_CALLS,
            model=self.model_id,
            latency_ms=1,
        )
        for event in response_events(response):
            yield event


@pytest.mark.asyncio
async def test_fake_provider_delta_reaches_console_before_final_response():
    stream = StringIO()
    io = ConsoleIO(stream)
    runtime_events = MemoryEventSink()
    product = RuntimeProductEventProjector(
        "session-1", ConsoleProductEventSink(io)
    )
    run, _ = make_context(
        sink=CompositeEventSink((runtime_events, product)), run_id="run-1"
    )
    llm = GatedStream()
    task = asyncio.create_task(
        NodeContext(run=run, _llm=llm).call_llm(
            LLMRequest(
                messages=(LLMMessage(role=LLMRole.USER, content="hello"),)
            )
        )
    )

    await llm.first_delta.wait()
    assert "FLEET\n  实时" in stream.getvalue()
    assert io.state.active is not None
    assert io.state.active.content == "实时"
    assert not task.done()

    llm.release.set()
    response = await task
    assert response.text == "实时完成"
    assert "实时完成" in stream.getvalue()
    assert io.state.active is not None
    assert io.state.active.content == "实时完成"
    assert io.state.scrollback == ()


@pytest.mark.asyncio
async def test_first_run_can_be_cancelled_by_actor_and_session_remains_open(tmp_path):
    gate = asyncio.Event()
    llm = FakeLLM(
        (),
        model_id="fake-model",
        capabilities=ModelCapabilities(True, False, True, 128_000),
        gate=gate,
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
    project = await create_project(application, actor_id="operator")
    task = asyncio.create_task(
        application.sessions.start_session(
            query="long first turn",
            environment_id="demo",
            actor_id="operator",
            project_id=project.project_id,
        )
    )
    try:
        while not llm.requests:
            await asyncio.sleep(0)
        cancelled = await application.sessions.cancel_actor_run(actor_id="operator")
        with pytest.raises(asyncio.CancelledError):
            await task
        metadata = await application.sessions.get_session(
            session_id=cancelled.session_id, actor_id="operator"
        )
        runs = await application.session_store.list_runs(cancelled.session_id)
    finally:
        await application.close()

    assert metadata.status is SessionStatus.OPEN
    assert runs[-1].status is RunStatus.CANCELLED


@pytest.mark.asyncio
async def test_cancelled_prompt_is_closed_before_the_next_turn(tmp_path):
    llm = CancelThenRespondLLM()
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
    project = await create_project(application, actor_id="operator")
    first = asyncio.create_task(
        application.sessions.start_session(
            query="PRINT_ONE_HUNDRED_ITEMS",
            environment_id="demo",
            actor_id="operator",
            project_id=project.project_id,
        )
    )
    try:
        await llm.first_started.wait()
        cancelled = await application.sessions.cancel_actor_run(actor_id="operator")
        with pytest.raises(asyncio.CancelledError):
            await first
        metadata = await application.sessions.get_session(
            session_id=cancelled.session_id, actor_id="operator"
        )
        second = await application.sessions.submit_message(
            session_id=cancelled.session_id,
            user_input="Reply exactly SESSION_CONTINUES",
            actor_id="operator",
            expected_revision=metadata.revision,
        )
        messages = await application.session_store.list_messages(cancelled.session_id)
    finally:
        await application.close()

    assert second.response.answer == "SESSION_CONTINUES"
    assert [message.role.value for message in messages] == [
        "user", "assistant", "user", "assistant"
    ]
    assert messages[1].protocol == {
        "error": {"code": "run_cancelled", "name": "RunCancelledError"}
    }
    assert "must not be continued" in (messages[1].content or "")
    assert [message.role.value for message in llm.requests[1].messages[-3:]] == [
        "user", "assistant", "user"
    ]
