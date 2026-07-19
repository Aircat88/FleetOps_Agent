from __future__ import annotations

import asyncio
from dataclasses import FrozenInstanceError
import json

import pytest

from fleetops.agent_runtime.budgets import (
    BudgetExceeded,
    BudgetLimits,
    BudgetTracker,
)
from fleetops.agent_runtime.events import (
    CompositeEventSink,
    EventEmitter,
    RuntimeEventType,
)
from fleetops.agent_runtime.run_context import RunContext
from fleetops.testing.fake_event_sink import MemoryEventSink
from tests.conftest import make_context, make_spec


def test_discrete_budgets_do_not_increment_past_limit():
    tracker = BudgetTracker(
        BudgetLimits(max_steps=1, max_llm_calls=1, max_tool_calls=1, max_wall_seconds=10)
    )
    tracker.consume_step()
    tracker.consume_llm_call()
    tracker.consume_tool_call()
    with pytest.raises(BudgetExceeded):
        tracker.consume_step()
    with pytest.raises(BudgetExceeded):
        tracker.consume_llm_call()
    with pytest.raises(BudgetExceeded):
        tracker.consume_tool_call()
    assert (tracker.steps, tracker.llm_calls, tracker.tool_calls) == (1, 1, 1)


def test_token_budget_records_actual_usage_before_raising():
    tracker = BudgetTracker(BudgetLimits(max_tokens=5))
    with pytest.raises(BudgetExceeded) as caught:
        tracker.add_tokens(7)
    assert caught.value.dimension == "tokens"
    assert tracker.snapshot().tokens == 7


def test_wall_clock_is_deterministic_and_hard_limited():
    now = [10.0]
    tracker = BudgetTracker(
        BudgetLimits(max_wall_seconds=2.0), clock=lambda: now[0]
    )
    now[0] = 11.5
    assert tracker.remaining_wall_seconds() == pytest.approx(0.5)
    now[0] = 12.0
    with pytest.raises(BudgetExceeded) as caught:
        tracker.check_wall_time()
    assert caught.value.dimension == "wall_seconds"


def test_run_spec_is_frozen():
    spec = make_spec()
    with pytest.raises(FrozenInstanceError):
        spec.model_id = "changed"  # type: ignore[misc]


@pytest.mark.asyncio
async def test_two_run_contexts_have_independent_controls_and_sequences():
    first, first_sink = make_context(run_id="run-a")
    second, second_sink = make_context(run_id="run-b")
    first.budget.consume_step()
    first.cancellation.cancel()
    await first.events.emit(RuntimeEventType.NODE_STARTED, {"node": "a"})
    await second.events.emit(RuntimeEventType.NODE_STARTED, {"node": "b"})
    assert first.budget.steps == 1
    assert second.budget.steps == 0
    assert first.cancellation.is_cancelled
    assert not second.cancellation.is_cancelled
    assert first_sink.events[0].sequence == second_sink.events[0].sequence == 1
    assert first_sink.events[0].run_id == "run-a"
    assert second_sink.events[0].run_id == "run-b"


@pytest.mark.asyncio
async def test_event_emitter_serializes_concurrent_sequence_numbers():
    sink = MemoryEventSink()
    emitter = EventEmitter("run-concurrent", sink)
    await asyncio.gather(
        *(emitter.emit(RuntimeEventType.NODE_STARTED, {"node": str(index)}) for index in range(25))
    )
    assert [event.sequence for event in sink.events] == list(range(1, 26))
    for event in sink.events:
        json.dumps(event.to_dict())


@pytest.mark.asyncio
async def test_composite_sink_preserves_configured_order():
    order = []

    class Sink:
        def __init__(self, name):
            self.name = name

        async def emit(self, event):
            order.append((self.name, event.sequence))

    emitter = EventEmitter("run", CompositeEventSink((Sink("first"), Sink("second"))))
    await emitter.emit(RuntimeEventType.RUN_STARTED)
    assert order == [("first", 1), ("second", 1)]

