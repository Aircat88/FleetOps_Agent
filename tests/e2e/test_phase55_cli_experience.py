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
    LLMRole,
    ModelCapabilities,
    TokenUsage,
)
from fleetops.testing.fake_event_sink import MemoryEventSink
from fleetops.testing.fake_llm import FakeLLM
from tests.conftest import make_context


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
    assert "FleetOps> 实时" in stream.getvalue()
    assert not task.done()

    llm.release.set()
    response = await task
    assert response.text == "实时完成"
    assert "实时完成" in stream.getvalue()


@pytest.mark.asyncio
async def test_first_run_can_be_cancelled_by_actor_and_session_remains_open(tmp_path):
    gate = asyncio.Event()
    llm = FakeLLM(
        (),
        model_id="fake-model",
        capabilities=ModelCapabilities(True, False, True, None),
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
    task = asyncio.create_task(
        application.sessions.start_session(
            query="long first turn",
            environment_id="demo",
            actor_id="operator",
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
