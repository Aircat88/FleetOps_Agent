from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

from fleetops.agent_runtime.budgets import ModelRetryExhausted
from fleetops.agent_runtime.workflow.node import NodeContext
from fleetops.llm.errors import LLMCallError, LLMErrorCategory, LLMErrorInfo
from fleetops.llm.events import (
    reasoning_delta,
    reasoning_start,
    response_start,
    text_delta,
    text_start,
)
from fleetops.llm.retry import LLMRetryPolicy
from fleetops.llm.types import LLMMessage, LLMRequest, LLMRole, ModelCapabilities
from tests.conftest import make_context


def request() -> LLMRequest:
    return LLMRequest(messages=(LLMMessage(role=LLMRole.USER, content="hi"),))


class FailingAfterDelta:
    model_id = "fake-model"
    capabilities = ModelCapabilities(False, False, True, None)

    def __init__(self) -> None:
        self.calls = 0
        self.closed = False

    async def stream(self, _request):
        self.calls += 1
        try:
            yield response_start("response-1", self.model_id, datetime.now(timezone.utc))
            yield text_start("text-0")
            yield text_delta("text-0", "partial")
            raise LLMCallError(
                LLMErrorInfo(
                    LLMErrorCategory.CONNECTION,
                    "safe failure",
                    retryable=True,
                )
            )
        finally:
            self.closed = True


@pytest.mark.asyncio
async def test_visible_delta_disables_retry_and_closes_provider_iterator():
    client = FailingAfterDelta()
    run, sink = make_context()
    node = NodeContext(
        run=run,
        _llm=client,
        _llm_retry=LLMRetryPolicy((0.0, 0.0)),
    )

    with pytest.raises(ModelRetryExhausted):
        await node.call_llm(request())

    assert client.calls == 1
    assert client.closed
    assert [
        event.payload["text"]
        for event in sink.events
        if event.type.value == "llm_text_delta"
    ] == ["partial"]


class WaitingStream:
    model_id = "fake-model"
    capabilities = ModelCapabilities(False, False, True, None)

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.closed = False

    async def stream(self, _request):
        try:
            yield response_start("response-2", self.model_id, datetime.now(timezone.utc))
            self.started.set()
            await asyncio.Event().wait()
        finally:
            self.closed = True


class ReasoningThenWait:
    model_id = "fake-model"
    capabilities = ModelCapabilities(False, False, True, None)

    def __init__(self) -> None:
        self.closed = False

    async def stream(self, _request):
        try:
            yield response_start("response-3", self.model_id, datetime.now(timezone.utc))
            yield reasoning_start("reasoning-0")
            yield reasoning_delta("reasoning-0", "source ID is unavailable")
            await asyncio.Event().wait()
        finally:
            self.closed = True


@pytest.mark.asyncio
async def test_task_cancellation_closes_waiting_provider_iterator():
    client = WaitingStream()
    run, _ = make_context()
    task = asyncio.create_task(NodeContext(run=run, _llm=client).call_llm(request()))
    await client.started.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert client.closed


@pytest.mark.asyncio
async def test_timeout_persists_reasoning_summary():
    client = ReasoningThenWait()
    run, sink = make_context()
    node = NodeContext(run=run, _llm=client, provider_timeout_seconds=0.01)

    with pytest.raises(ModelRetryExhausted):
        await node.call_llm(request())

    summaries = [
        event for event in sink.events
        if event.type.value == "llm_reasoning_summary"
    ]
    assert len(summaries) == 1
    assert summaries[0].payload == {
        "text": "source ID is unavailable",
        "delta_count": 1,
        "character_count": 24,
        "utf8_byte_count": 24,
        "outcome": "timeout",
    }
    assert client.closed
