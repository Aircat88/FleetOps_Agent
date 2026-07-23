from __future__ import annotations

import pytest

from fleetops.agent_runtime.budgets import BudgetLimits, BudgetTracker
from fleetops.agent_runtime.run_context import RunContext, RunSpec
from fleetops.testing.fake_event_sink import MemoryEventSink


def make_spec(
    *,
    model_id: str = "fake-model",
    tool_names: tuple[str, ...] = (),
    max_environment: str = "demo",
    workflow_id: str = "test.workflow",
    workflow_version: str = "v1",
) -> RunSpec:
    return RunSpec(
        agent_id="test-agent",
        agent_version="v1",
        workflow_id=workflow_id,
        workflow_version=workflow_version,
        environment_id=max_environment,
        model_id=model_id,
        tool_names=tool_names,
        prompt_version="test-prompt-v1",
        policy_version="test-policy-v1",
    )


def make_context(
    *,
    spec: RunSpec | None = None,
    limits: BudgetLimits | None = None,
    sink: MemoryEventSink | None = None,
    run_id: str = "run-test",
    clock=None,
) -> tuple[RunContext, MemoryEventSink]:
    actual_sink = sink or MemoryEventSink()
    budget = BudgetTracker(limits or BudgetLimits(), **({"clock": clock} if clock else {}))
    context = RunContext.create(
        actor_id="actor-1",
        spec=spec or make_spec(),
        budget=budget,
        event_sink=actual_sink,
        run_id=run_id,
    )
    return context, actual_sink


@pytest.fixture
def make_run_context():
    def factory(
        *,
        environment_id: str = "demo",
        tool_names: tuple[str, ...] = (),
    ) -> RunContext:
        spec = make_spec(max_environment=environment_id, tool_names=tool_names)
        context, _ = make_context(spec=spec)
        return context

    return factory
