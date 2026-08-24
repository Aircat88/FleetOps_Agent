from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace

import pytest

from fleetops.agent_runtime.budgets import BudgetLimits
from fleetops.agent_runtime.events import RuntimeEventType
from fleetops.agent_runtime.runtime import AgentRuntime
from fleetops.agent_runtime.workflow.definition import WorkflowDefinition
from fleetops.agent_runtime.workflow.node import NodeContext
from fleetops.agent_runtime.workflow.runner import WorkflowRunner
from fleetops.agent_runtime.workflow.types import (
    END,
    NodeResult,
    RunStatus,
    RuntimeConfigurationError,
)
from fleetops.llm.types import (
    FinishReason,
    LLMMessage,
    LLMRequest,
    LLMResponse,
    LLMRole,
    TokenUsage,
    LLMToolSpec,
    ModelCapabilities,
)
from fleetops.agent_runtime.run_context import RunUsageAccumulator
from fleetops.llm.events import (
    response_finish, response_start, tool_call, tool_input_delta,
    tool_input_end, tool_input_start,
)
from fleetops.llm.errors import LLMCallError, LLMErrorCategory, LLMErrorInfo
from fleetops.testing.fake_llm import FakeLLM
from tests.conftest import make_context, make_spec


@dataclass(frozen=True)
class State:
    visits: tuple[str, ...] = ()


class RouteNode:
    def __init__(self, name: str, route: str = "next"):
        self.name = name
        self.route = route

    async def run(self, state: State, context: NodeContext):
        del context
        return NodeResult(replace(state, visits=state.visits + (self.name,)), self.route)


class FailingNode:
    async def run(self, state, context):
        del state, context
        raise RuntimeError("sensitive failure text")


class ModelNode:
    async def run(self, state, context):
        await context.call_llm(
            LLMRequest(messages=(LLMMessage(role=LLMRole.USER, content="hi"),))
        )
        return NodeResult(state, "done")


def llm(responses=()):
    return FakeLLM(responses, model_id="fake-model")


def context_for(definition, *, limits=None, fake_llm=None):
    spec = make_spec(
        workflow_id=definition.workflow_id,
        workflow_version=definition.version,
    )
    context, sink = make_context(spec=spec, limits=limits)
    node_context = NodeContext(
        run=context,
        _llm=fake_llm or llm(),
    )
    return context, sink, node_context


class FragmentedCompletionLLM:
    model_id = "fake-model"
    capabilities = ModelCapabilities(True, False, True, 128_000)

    async def stream(self, request):
        del request
        started = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
        chunks = (
            '{"outcome":"informational","answer":"Hel',
            'lo ',
            'world","claimed_action_ids":[],"secret":"not-visible"}',
        )
        yield response_start("response-1", self.model_id, started)
        yield tool_input_start("completion-1", "fleetops_submit_completion")
        for chunk in chunks:
            yield tool_input_delta("completion-1", chunk)
        arguments = "".join(chunks)
        yield tool_input_end("completion-1")
        yield tool_call("completion-1", "fleetops_submit_completion", arguments)
        usage = TokenUsage(input_tokens=5, output_tokens=3)
        yield response_finish(FinishReason.TOOL_CALLS, usage, 2)

    async def generate(self, request):
        from fleetops.llm.collector import collect_stream
        return await collect_stream(self.stream(request))


@pytest.mark.asyncio
async def test_two_nodes_route_and_complete_once():
    definition = WorkflowDefinition(
        "test.workflow",
        "v1",
        "first",
        {"first": RouteNode("first"), "second": RouteNode("second", "done")},
        {("first", "next"): "second", ("second", "done"): END},
    )
    _, sink, node_context = context_for(definition)
    outcome = await WorkflowRunner().run(definition, State(), node_context)
    assert outcome.status is RunStatus.COMPLETED
    assert outcome.state.visits == ("first", "second")
    assert [event.type for event in sink.events].count(RuntimeEventType.RUN_STARTED) == 1


@pytest.mark.asyncio
async def test_completion_answer_is_projected_as_safe_incremental_text():
    definition = WorkflowDefinition(
        "test.workflow", "v1", "node",
        {"node": RouteNode("node", "done")}, {("node", "done"): END},
    )
    _, sink, node_context = context_for(
        definition, fake_llm=FragmentedCompletionLLM()
    )
    request = LLMRequest(
        messages=(LLMMessage(role=LLMRole.USER, content="hi"),),
        tools=(LLMToolSpec(
            name="fleetops_submit_completion", description="complete",
            input_schema={"type": "object"}, presentation_text_field="answer",
        ),),
    )

    response = await node_context.call_llm(request)

    deltas = [
        event.payload["text"] for event in sink.events
        if event.type is RuntimeEventType.LLM_TEXT_DELTA
    ]
    assert deltas == ["Hel", "lo ", "world"]
    assert response.tool_calls[0].arguments_json.endswith('"not-visible"}')
    assert "not-visible" not in str(deltas)


@pytest.mark.asyncio
async def test_unknown_route_returns_failed_outcome_and_event():
    definition = WorkflowDefinition(
        "test.workflow",
        "v1",
        "node",
        {"node": RouteNode("node", "unknown")},
        {("node", "done"): END},
    )
    _, sink, node_context = context_for(definition)
    outcome = await WorkflowRunner().run(definition, State(), node_context)
    assert outcome.status is RunStatus.FAILED
    assert outcome.error_code == "unknown_route"
    assert sink.events[-1].type is RuntimeEventType.RUN_FAILED


@pytest.mark.asyncio
async def test_node_exception_is_safe_failed_outcome():
    definition = WorkflowDefinition(
        "test.workflow",
        "v1",
        "node",
        {"node": FailingNode()},
        {("node", "done"): END},
    )
    _, sink, node_context = context_for(definition)
    outcome = await WorkflowRunner().run(definition, State(), node_context)
    assert outcome.status is RunStatus.FAILED
    assert outcome.error_message == "Workflow execution failed"
    assert "sensitive failure text" not in str(sink.events[-1].payload)


@pytest.mark.asyncio
async def test_non_retryable_model_rejection_has_distinct_terminal_status():
    definition = WorkflowDefinition(
        "test.workflow",
        "v1",
        "model",
        {"model": ModelNode()},
        {("model", "done"): END},
    )
    failure = LLMCallError(LLMErrorInfo(
        category=LLMErrorCategory.INVALID_REQUEST,
        safe_message="Model provider rejected the request",
        retryable=False,
        status_code=400,
    ))
    fake = llm([failure])
    _, sink, node_context = context_for(definition, fake_llm=fake)

    outcome = await WorkflowRunner().run(definition, State(), node_context)

    assert outcome.status is RunStatus.MODEL_REQUEST_REJECTED
    assert outcome.error_code == "model_request_rejected"
    assert len(fake.requests) == 1
    assert sink.events[-1].type is RuntimeEventType.MODEL_REQUEST_REJECTED


@pytest.mark.parametrize(
    ("category", "error_code"),
    [
        (LLMErrorCategory.QUOTA, "model_quota_exhausted"),
        (LLMErrorCategory.AUTHENTICATION, "model_authentication_failed"),
    ],
)
@pytest.mark.asyncio
async def test_model_rejection_preserves_actionable_failure_category(category, error_code):
    definition = WorkflowDefinition(
        "test.workflow",
        "v1",
        "model",
        {"model": ModelNode()},
        {("model", "done"): END},
    )
    failure = LLMCallError(LLMErrorInfo(
        category=category,
        safe_message="Model provider request failed",
        retryable=False,
    ))
    fake = llm([failure])
    _, sink, node_context = context_for(definition, fake_llm=fake)

    outcome = await WorkflowRunner().run(definition, State(), node_context)

    assert outcome.status is RunStatus.MODEL_REQUEST_REJECTED
    assert outcome.error_code == error_code
    assert sink.events[-1].payload["category"] == category.value


@pytest.mark.asyncio
async def test_explicit_loop_consumes_steps_until_budget_termination():
    definition = WorkflowDefinition(
        "test.workflow",
        "v1",
        "loop",
        {"loop": RouteNode("loop", "again")},
        {("loop", "again"): "loop"},
    )
    limits = BudgetLimits(
        max_steps=2, max_llm_calls=1, max_tool_calls=1, max_wall_seconds=10
    )
    _, _, node_context = context_for(definition, limits=limits)
    outcome = await WorkflowRunner().run(definition, State(), node_context)
    assert outcome.status is RunStatus.BUDGET_EXCEEDED
    assert outcome.state.visits == ("loop", "loop")
    assert outcome.budget.steps == 2


@pytest.mark.asyncio
async def test_wall_clock_timeout_cancels_node_and_returns_budget_outcome():
    started = asyncio.Event()
    node = BlockingNode(started)
    definition = WorkflowDefinition(
        "test.workflow", "v1", "block", {"block": node}, {("block", "done"): END}
    )
    limits = BudgetLimits(
        max_steps=2, max_llm_calls=1, max_tool_calls=1, max_wall_seconds=0.01
    )
    _, _, node_context = context_for(definition, limits=limits)
    outcome = await WorkflowRunner().run(definition, State(), node_context)
    assert outcome.status is RunStatus.BUDGET_EXCEEDED
    assert outcome.error_message == "Budget exceeded: wall_seconds"
    assert node.cancelled


@pytest.mark.asyncio
async def test_node_raised_timeout_is_not_misclassified_as_wall_budget():
    class TimeoutNode:
        async def run(self, state, context):
            del state, context
            raise TimeoutError("local node timeout")

    definition = WorkflowDefinition(
        "test.workflow",
        "v1",
        "node",
        {"node": TimeoutNode()},
        {("node", "done"): END},
    )
    _, _, node_context = context_for(definition)
    outcome = await WorkflowRunner().run(definition, State(), node_context)
    assert outcome.status is RunStatus.FAILED
    assert outcome.error_code == "workflow_failed"


@pytest.mark.asyncio
async def test_branch_can_skip_non_required_node():
    definition = WorkflowDefinition(
        "test.workflow",
        "v1",
        "scope",
        {"scope": RouteNode("scope", "skip"), "unused": RouteNode("unused")},
        {("scope", "skip"): END, ("unused", "next"): END},
    )
    _, _, node_context = context_for(definition)
    outcome = await WorkflowRunner().run(definition, State(), node_context)
    assert outcome.state.visits == ("scope",)


class BlockingNode:
    def __init__(self, started: asyncio.Event):
        self.started = started
        self.cancelled = False

    async def run(self, state, context):
        del context
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return NodeResult(state, "done")


@pytest.mark.asyncio
async def test_cancellation_token_cancels_running_workflow_and_propagates():
    started = asyncio.Event()
    node = BlockingNode(started)
    definition = WorkflowDefinition(
        "test.workflow", "v1", "block", {"block": node}, {("block", "done"): END}
    )
    context, sink, _ = context_for(definition)
    runtime = AgentRuntime(WorkflowRunner(), llm())
    task = asyncio.create_task(runtime.run_workflow(definition, State(), context))
    await started.wait()
    context.cancellation.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert node.cancelled
    assert sink.events[-1].type is RuntimeEventType.RUN_CANCELLED


@pytest.mark.asyncio
async def test_external_task_cancel_has_same_semantics():
    started = asyncio.Event()
    node = BlockingNode(started)
    definition = WorkflowDefinition(
        "test.workflow", "v1", "block", {"block": node}, {("block", "done"): END}
    )
    context, sink, _ = context_for(definition)
    runtime = AgentRuntime(WorkflowRunner(), llm())
    task = asyncio.create_task(runtime.run_workflow(definition, State(), context))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert node.cancelled
    assert sink.events[-1].type is RuntimeEventType.RUN_CANCELLED


@pytest.mark.asyncio
async def test_runtime_rejects_snapshot_mismatch_before_run_started():
    definition = WorkflowDefinition(
        "different.workflow",
        "v1",
        "node",
        {"node": RouteNode("node", "done")},
        {("node", "done"): END},
    )
    context, sink = make_context()
    runtime = AgentRuntime(WorkflowRunner(), llm())
    with pytest.raises(RuntimeConfigurationError):
        await runtime.run_workflow(definition, State(), context)
    assert sink.events == []


@pytest.mark.asyncio
async def test_llm_usage_over_budget_emits_completed_once_then_raises():
    response = LLMResponse(
        text="ok",
        usage=TokenUsage(input_tokens=4, output_tokens=4, total_tokens=8),
        finish_reason=FinishReason.STOP,
        model="fake-model",
        latency_ms=1,
    )
    definition = WorkflowDefinition(
        "test.workflow",
        "v1",
        "node",
        {"node": RouteNode("node", "done")},
        {("node", "done"): END},
    )
    limits = BudgetLimits(
        max_steps=2,
        max_llm_calls=1,
        max_tool_calls=1,
        max_wall_seconds=20,
        max_tokens=5,
    )
    _, sink, node_context = context_for(
        definition, limits=limits, fake_llm=llm([response])
    )
    with pytest.raises(Exception) as caught:
        await node_context.call_llm(
            LLMRequest(messages=(LLMMessage(role=LLMRole.USER, content="hi"),))
        )
    assert getattr(caught.value, "dimension", None) == "tokens"
    completed = [e for e in sink.events if e.type is RuntimeEventType.LLM_COMPLETED]
    assert len(completed) == 1
    assert completed[0].payload["over_budget"] is True
    assert node_context.run.budget.tokens == 8


def test_run_usage_is_complete_only_when_every_call_reports_usage():
    usage = RunUsageAccumulator()
    usage.record_llm(
        input_tokens=3, output_tokens=2, cached_tokens=0,
        latency_ms=10, usage_reported=True,
    )
    assert usage.usage_reported is True
    usage.record_llm(
        input_tokens=0, output_tokens=0, cached_tokens=0,
        latency_ms=5, usage_reported=False,
    )
    assert usage.usage_reported is False
