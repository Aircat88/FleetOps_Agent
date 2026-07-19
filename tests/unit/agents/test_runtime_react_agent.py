from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from examples.agents.runtime_react.agent import (
    AGENT_ID,
    AGENT_VERSION,
    RuntimeReActAgent,
)
from examples.agents.runtime_react.calculator import calculator_registration
from examples.agents.runtime_react.prompts import PROMPT_VERSION
from examples.agents.runtime_react.schemas import (
    ChatTurn,
    ReactChatRequest,
    TerminationReason,
)
from examples.agents.runtime_react.workflow import WORKFLOW_ID, WORKFLOW_VERSION
from fleetops.agent_runtime.budgets import BudgetLimits
from fleetops.agent_runtime.run_context import RunSpec
from fleetops.agent_runtime.runtime import AgentRuntime
from fleetops.agent_runtime.tools.types import ToolResult
from fleetops.agent_runtime.workflow.runner import WorkflowRunner
from fleetops.agent_runtime.workflow.types import (
    RunStatus,
    RuntimeConfigurationError,
)
from fleetops.llm.types import (
    FinishReason,
    LLMRequest,
    LLMResponse,
    LLMToolCall,
    ModelCapabilities,
    TokenUsage,
)
from fleetops.testing.fake_llm import FakeLLM
from fleetops.testing.fake_tool import FakeToolInvoker
from tests.conftest import make_context


def tool_capabilities() -> ModelCapabilities:
    return ModelCapabilities(True, False, False, None)


def llm_response(
    *,
    text: str | None = None,
    tool_calls: tuple[LLMToolCall, ...] = (),
) -> LLMResponse:
    return LLMResponse(
        text=text,
        tool_calls=tool_calls,
        usage=TokenUsage(input_tokens=5, output_tokens=5, total_tokens=10),
        finish_reason=(
            FinishReason.TOOL_CALLS if tool_calls else FinishReason.STOP
        ),
        model="fake-model",
        latency_ms=1,
    )


def spec(tool_names: tuple[str, ...] = ()) -> RunSpec:
    return RunSpec(
        agent_id=AGENT_ID,
        agent_version=AGENT_VERSION,
        workflow_id=WORKFLOW_ID,
        workflow_version=WORKFLOW_VERSION,
        environment_id="demo",
        model_id="fake-model",
        tool_names=tool_names,
        prompt_version=PROMPT_VERSION,
        policy_version="test-policy-v1",
    )


@pytest.mark.asyncio
async def test_direct_answer_uses_reason_and_finalize_without_tools():
    llm = FakeLLM([llm_response(text="Hello from the Runtime.")])
    tools = FakeToolInvoker([])
    agent = RuntimeReActAgent.create(
        AgentRuntime(WorkflowRunner(), llm, tools)
    )
    context, sink = make_context(spec=spec(), run_id="react-direct")

    outcome = await agent.run(
        ReactChatRequest(
            query="Hello",
            environment_id="demo",
            history=(ChatTurn(role="assistant", content="Previous answer"),),
        ),
        context,
    )

    assert outcome.status is RunStatus.COMPLETED
    assert outcome.state.response is not None
    assert outcome.state.response.answer == "Hello from the Runtime."
    assert outcome.state.response.termination_reason is TerminationReason.ANSWERED
    assert tools.calls == []
    assert len(llm.requests) == 1
    assert [message.role.value for message in llm.requests[0].messages] == [
        "system",
        "assistant",
        "user",
    ]
    nodes = [
        event.payload["node"]
        for event in sink.events
        if event.type.value == "node_started"
    ]
    assert nodes == ["reason", "finalize"]


@pytest.mark.asyncio
async def test_tool_call_round_trip_is_visible_to_the_workflow_and_model():
    call = LLMToolCall(
        id="call-1",
        name="calculator_evaluate",
        arguments_json='{"expression":"23*17"}',
    )
    llm = FakeLLM(
        [llm_response(tool_calls=(call,)), llm_response(text="23 × 17 is 391.")],
        capabilities=tool_capabilities(),
    )
    tools = FakeToolInvoker(
        [
            ToolResult.success(
                "Calculation result: 391.",
                evidence_refs=("ev-react-1",),
            )
        ]
    )
    definition = calculator_registration().definition
    agent = RuntimeReActAgent.create(
        AgentRuntime(WorkflowRunner(), llm, tools), (definition,)
    )
    context, sink = make_context(
        spec=spec((definition.name,)), run_id="react-tool"
    )

    outcome = await agent.run(
        ReactChatRequest(
            query="What is 23 multiplied by 17?", environment_id="demo"
        ),
        context,
    )

    assert outcome.status is RunStatus.COMPLETED
    response = outcome.state.response
    assert response is not None
    assert response.answer == "23 × 17 is 391."
    assert response.evidence_refs == ("ev-react-1",)
    assert response.tool_observations[0].tool_name == "calculator_evaluate"
    assert len(tools.calls) == 1
    assert len(llm.requests) == 2
    assert llm.requests[0].tool_choice == "auto"
    assert llm.requests[0].tools[0].name == "calculator_evaluate"
    assert "explicit calculations" in llm.requests[0].tools[0].description
    assert "calculator_evaluate" in llm.requests[0].messages[0].content
    assert [message.role.value for message in llm.requests[1].messages][-2:] == [
        "assistant",
        "tool",
    ]
    nodes = [
        event.payload["node"]
        for event in sink.events
        if event.type.value == "node_started"
    ]
    assert nodes == ["reason", "act", "reason", "finalize"]


@pytest.mark.asyncio
async def test_multiple_model_actions_are_separate_workflow_steps():
    calls = (
        LLMToolCall(
            id="call-1",
            name="calculator_evaluate",
            arguments_json='{"expression":"1+2"}',
        ),
        LLMToolCall(
            id="call-2",
            name="calculator_evaluate",
            arguments_json='{"expression":"3*4"}',
        ),
    )
    llm = FakeLLM(
        [llm_response(tool_calls=calls), llm_response(text="Done.")],
        capabilities=tool_capabilities(),
    )
    tools = FakeToolInvoker(
        [ToolResult.success("3"), ToolResult.success("12")]
    )
    definition = calculator_registration().definition
    agent = RuntimeReActAgent.create(
        AgentRuntime(WorkflowRunner(), llm, tools), (definition,)
    )
    context, sink = make_context(spec=spec((definition.name,)))

    outcome = await agent.run(
        ReactChatRequest(query="Do two calculations", environment_id="demo"),
        context,
    )

    assert outcome.status is RunStatus.COMPLETED
    assert len(tools.calls) == 2
    nodes = [
        event.payload["node"]
        for event in sink.events
        if event.type.value == "node_started"
    ]
    assert nodes == ["reason", "act", "act", "reason", "finalize"]
    assert context.budget.tool_calls == 2


@pytest.mark.asyncio
async def test_empty_or_duplicate_model_tool_output_takes_invalid_branch():
    duplicate_calls = (
        LLMToolCall(id="same", name="calculator_evaluate", arguments_json="{}"),
        LLMToolCall(id="same", name="calculator_evaluate", arguments_json="{}"),
    )
    definition = calculator_registration().definition
    for response in (
        llm_response(),
        llm_response(tool_calls=duplicate_calls),
    ):
        llm = FakeLLM([response], capabilities=tool_capabilities())
        agent = RuntimeReActAgent.create(
            AgentRuntime(WorkflowRunner(), llm, FakeToolInvoker([])),
            (definition,),
        )
        context, _ = make_context(spec=spec((definition.name,)))
        outcome = await agent.run(
            ReactChatRequest(query="test", environment_id="demo"), context
        )
        assert outcome.state.response is not None
        assert (
            outcome.state.response.termination_reason
            is TerminationReason.INVALID_MODEL_OUTPUT
        )


@pytest.mark.asyncio
async def test_capability_and_snapshot_mismatch_fail_before_run_started():
    definition = calculator_registration().definition
    agent = RuntimeReActAgent.create(
        AgentRuntime(WorkflowRunner(), FakeLLM([]), FakeToolInvoker([])),
        (definition,),
    )
    context, sink = make_context(spec=spec((definition.name,)))
    with pytest.raises(RuntimeConfigurationError, match="tool calling"):
        await agent.run(
            ReactChatRequest(query="calculate", environment_id="demo"), context
        )
    assert sink.events == []

    capable = FakeLLM([], capabilities=tool_capabilities())
    agent = RuntimeReActAgent.create(
        AgentRuntime(WorkflowRunner(), capable, FakeToolInvoker([])),
        (definition,),
    )
    bad_context, bad_sink = make_context(
        spec=replace(spec((definition.name,)), prompt_version="wrong")
    )
    with pytest.raises(RuntimeConfigurationError, match="prompt snapshot"):
        await agent.run(
            ReactChatRequest(query="calculate", environment_id="demo"),
            bad_context,
        )
    assert bad_sink.events == []


@pytest.mark.asyncio
async def test_runtime_step_budget_terminates_the_react_loop():
    definition = calculator_registration().definition
    call = LLMToolCall(
        id="call-1", name=definition.name, arguments_json="{}"
    )
    llm = FakeLLM(
        [llm_response(tool_calls=(call,))], capabilities=tool_capabilities()
    )
    tools = FakeToolInvoker([ToolResult.success("unused")])
    agent = RuntimeReActAgent.create(
        AgentRuntime(WorkflowRunner(), llm, tools), (definition,)
    )
    limits = BudgetLimits(
        max_steps=1,
        max_llm_calls=2,
        max_tool_calls=2,
        max_wall_seconds=10,
    )
    context, _ = make_context(
        spec=spec((definition.name,)), limits=limits
    )

    outcome = await agent.run(
        ReactChatRequest(query="keep acting", environment_id="demo"), context
    )

    assert outcome.status is RunStatus.BUDGET_EXCEEDED
    assert tools.calls == []


class EchoLLM:
    model_id = "fake-model"
    capabilities = ModelCapabilities(False, False, False, None)

    async def generate(self, request: LLMRequest) -> LLMResponse:
        last_user = next(
            message.content
            for message in reversed(request.messages)
            if message.role.value == "user"
        )
        return llm_response(text=f"reply:{last_user}")


@pytest.mark.asyncio
async def test_same_agent_concurrent_chat_runs_do_not_share_history():
    agent = RuntimeReActAgent.create(
        AgentRuntime(WorkflowRunner(), EchoLLM(), FakeToolInvoker([]))
    )
    first_context, _ = make_context(spec=spec(), run_id="react-a")
    second_context, _ = make_context(spec=spec(), run_id="react-b")

    first, second = await asyncio.gather(
        agent.run(
            ReactChatRequest(query="alpha", environment_id="demo"),
            first_context,
        ),
        agent.run(
            ReactChatRequest(query="beta", environment_id="demo"),
            second_context,
        ),
    )

    assert first.state.response is not None
    assert second.state.response is not None
    assert first.state.response.answer == "reply:alpha"
    assert second.state.response.answer == "reply:beta"
