from __future__ import annotations

import asyncio

import pytest

from fleetops.agent_runtime.workflow.node import NodeContext
from fleetops.agent_runtime.budgets import (
    BudgetLimits,
    DeadlineInsufficient,
    ModelRetryExhausted,
)
from fleetops.llm.errors import LLMCallError, LLMErrorCategory, LLMErrorInfo
from fleetops.llm.retry import LLMRetryPolicy
from fleetops.llm.types import FinishReason, LLMMessage, LLMRequest, LLMResponse, LLMRole
from fleetops.testing.fake_llm import FakeLLM
from fleetops.testing.fake_tool import FakeToolRuntime
from tests.conftest import make_context


def error(
    category: LLMErrorCategory,
    *,
    retryable: bool = True,
    retry_after: float | None = None,
) -> LLMCallError:
    return LLMCallError(
        LLMErrorInfo(
            category=category,
            safe_message="safe model failure",
            retryable=retryable,
            retry_after_seconds=retry_after,
        )
    )


def success() -> LLMResponse:
    return LLMResponse(
        text="ok",
        finish_reason=FinishReason.STOP,
        model="fake-model",
        latency_ms=1,
    )


def request() -> LLMRequest:
    return LLMRequest(messages=(LLMMessage(role=LLMRole.USER, content="hi"),))


@pytest.mark.parametrize(
    "category",
    [LLMErrorCategory.RATE_LIMIT, LLMErrorCategory.TIMEOUT],
)
@pytest.mark.asyncio
async def test_retryable_failure_succeeds_within_bound(category):
    llm = FakeLLM([error(category), success()])
    run, sink = make_context()
    node = NodeContext(
        run=run,
        tools=FakeToolRuntime([]),
        _llm=llm,
        _llm_retry=LLMRetryPolicy((0.0, 0.0)),
    )

    response = await node.call_llm(request())

    assert response.text == "ok"
    assert len(llm.requests) == 2
    assert run.budget.llm_calls == 2
    waits = [event for event in sink.events if event.type.value == "llm_retry_wait_started"]
    assert len(waits) == 1


@pytest.mark.asyncio
async def test_non_retryable_failure_fails_immediately():
    failure = error(LLMErrorCategory.AUTHENTICATION, retryable=False)
    llm = FakeLLM([failure])
    run, _ = make_context()
    node = NodeContext(run=run, tools=FakeToolRuntime([]), _llm=llm)

    with pytest.raises(ModelRetryExhausted):
        await node.call_llm(request())

    assert len(llm.requests) == 1


@pytest.mark.asyncio
async def test_retry_exhaustion_stops_after_two_retries():
    failures = [error(LLMErrorCategory.CONNECTION) for _ in range(3)]
    llm = FakeLLM(failures)
    run, _ = make_context()
    node = NodeContext(
        run=run,
        tools=FakeToolRuntime([]),
        _llm=llm,
        _llm_retry=LLMRetryPolicy((0.0, 0.0)),
    )

    with pytest.raises(ModelRetryExhausted):
        await node.call_llm(request())

    assert len(llm.requests) == 3
    assert run.budget.llm_calls == 3


@pytest.mark.asyncio
async def test_deadline_admission_rejects_before_starting_model_call():
    now = [0.0]
    llm = FakeLLM([success()])
    run, _ = make_context(
        limits=BudgetLimits(max_wall_seconds=10),
        clock=lambda: now[0],
    )
    now[0] = 4.0
    node = NodeContext(run=run, tools=FakeToolRuntime([]), _llm=llm)

    with pytest.raises(DeadlineInsufficient):
        await node.call_llm(request())

    assert llm.requests == []
    assert run.budget.llm_calls == 0


@pytest.mark.asyncio
async def test_wall_limited_model_timeout_is_deadline_insufficient():
    llm = FakeLLM([success()], gate=asyncio.Event())
    run, sink = make_context(limits=BudgetLimits(max_wall_seconds=0.05))
    node = NodeContext(
        run=run,
        tools=FakeToolRuntime([]),
        _llm=llm,
        min_llm_start_seconds=0.01,
        finalization_reserve_seconds=0.01,
        provider_timeout_seconds=1,
    )

    with pytest.raises(DeadlineInsufficient):
        await node.call_llm(request())

    failed = [event for event in sink.events if event.type.value == "llm_failed"]
    assert len(failed) == 1
    assert failed[0].payload["category"] == "timeout"


def test_retry_after_takes_priority_and_is_capped():
    policy = LLMRetryPolicy((0.5, 1.5), max_retry_delay=2.0)
    assert policy.delay_for(
        error(LLMErrorCategory.RATE_LIMIT, retry_after=30).info, 1
    ) == 2.0
    assert policy.delay_for(
        error(LLMErrorCategory.QUOTA, retryable=False, retry_after=1).info, 1
    ) is None
    assert policy.delay_for(error(LLMErrorCategory.TIMEOUT).info, 3) is None


@pytest.mark.asyncio
async def test_cancellation_interrupts_retry_wait():
    llm = FakeLLM([error(LLMErrorCategory.RATE_LIMIT, retry_after=30)])
    run, sink = make_context()
    node = NodeContext(
        run=run,
        tools=FakeToolRuntime([]),
        _llm=llm,
        _llm_retry=LLMRetryPolicy((30.0,), max_retry_delay=30.0),
    )
    task = asyncio.create_task(node.call_llm(request()))
    while not any(
        event.type.value == "llm_retry_wait_started" for event in sink.events
    ):
        await asyncio.sleep(0)

    run.cancellation.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(llm.requests) == 1
