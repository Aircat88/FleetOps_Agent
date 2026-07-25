from __future__ import annotations

import json

import pytest
from pydantic import BaseModel, ConfigDict

from fleetops.agent_runtime.run_context import RunSpec
from fleetops.agent_runtime.runtime import AgentRuntime
from fleetops.agent_runtime.workflow.runner import WorkflowRunner
from fleetops.agent_runtime.workflow.types import RunStatus, RuntimeConfigurationError
from fleetops.agents.fleetops.agent import AGENT_ID, AGENT_VERSION, FleetOpsAgent
from fleetops.agents.fleetops.context import FleetOpsContextAssembler
from fleetops.agents.fleetops.prompts import PROMPT_VERSION
from fleetops.agents.fleetops.schemas import FleetOpsRequest, FleetOpsResponseStatus
from fleetops.agents.fleetops.workflow import WORKFLOW_ID, WORKFLOW_VERSION
from fleetops.config.context import ContextSettings
from fleetops.llm.types import (
    FinishReason,
    LLMResponse,
    LLMToolCall,
    ModelCapabilities,
    TokenUsage,
)
from fleetops.testing.fake_llm import FakeLLM
from fleetops.testing.fake_tool import FakeToolRuntime
from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.registry import ToolRegistry
from fleetops.tools.core.types import (
    ToolDefinition,
    ToolDirective,
    ToolExecutionContext,
    ToolHandlerOutcome,
    ToolOutcome,
    ToolResult,
    ToolRisk,
    ToolTargetKind,
    UserInputRequest,
)
from tests.conftest import make_context


class EmptyInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class EmptyOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class LookupTool(FleetOpsTool):
    name = "test_lookup"
    description = "Return a trusted test observation for workflow contract tests."
    input_model = EmptyInput
    output_model = EmptyOutput

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name,
            description=self.description,
            input_model=self.input_model,
            output_model=self.output_model,
            read_only=True,
            concurrency_safe=True,
            exclusive=False,
            idempotent=True,
            risk=ToolRisk.LOW,
            timeout_seconds=1,
            target_kind=ToolTargetKind.NONE,
        )

    async def execute(
        self, request: BaseModel, context: ToolExecutionContext
    ) -> ToolHandlerOutcome:
        raise AssertionError("FakeToolRuntime owns execution in these node tests")


def registry() -> ToolRegistry:
    value = ToolRegistry()
    value.register(LookupTool())
    return value.freeze()


def llm_response(
    *, text: str | None = None, tool_calls: tuple[LLMToolCall, ...] = ()
) -> LLMResponse:
    return LLMResponse(
        text=text,
        tool_calls=tool_calls,
        usage=TokenUsage(input_tokens=10, output_tokens=5, total_tokens=15),
        finish_reason=FinishReason.TOOL_CALLS if tool_calls else FinishReason.STOP,
        model="fake-model",
        latency_ms=1,
    )


def capabilities() -> ModelCapabilities:
    return ModelCapabilities(True, False, False, None)


def spec(names: tuple[str, ...]) -> RunSpec:
    return RunSpec(
        agent_id=AGENT_ID,
        agent_version=AGENT_VERSION,
        workflow_id=WORKFLOW_ID,
        workflow_version=WORKFLOW_VERSION,
        environment_id="demo",
        model_id="fake-model",
        tool_names=names,
        prompt_version=PROMPT_VERSION,
        policy_version="test-policy-v1",
    )


def make_agent(llm: FakeLLM, runtime: FakeToolRuntime) -> FleetOpsAgent:
    tools = registry()
    return FleetOpsAgent.create(
        runtime=AgentRuntime(WorkflowRunner(), llm, runtime),
        tool_names=tools.snapshot().names,
        tool_registry=tools,
        assembler=FleetOpsContextAssembler(ContextSettings()),
    )


@pytest.mark.asyncio
async def test_direct_answer_exposes_only_registry_specs():
    llm = FakeLLM([llm_response(text="answer")], capabilities=capabilities())
    agent = make_agent(llm, FakeToolRuntime([]))
    context, _ = make_context(spec=spec(agent.tool_names), run_id="direct")

    outcome = await agent.run(
        FleetOpsRequest(query="question", environment_id="demo"), context
    )

    assert outcome.status is RunStatus.COMPLETED
    assert outcome.state.response.status is FleetOpsResponseStatus.ANSWERED
    assert tuple(tool.name for tool in llm.requests[0].tools) == ("test_lookup",)


@pytest.mark.asyncio
async def test_tool_call_and_result_enter_history_before_next_reasoning():
    call = LLMToolCall(id="call-1", name="test_lookup", arguments_json="{}")
    llm = FakeLLM(
        [llm_response(tool_calls=(call,)), llm_response(text="evidence-based answer")],
        capabilities=capabilities(),
    )
    agent = make_agent(llm, FakeToolRuntime([ToolResult.success("observed")]))
    context, _ = make_context(spec=spec(agent.tool_names), run_id="tool-loop")

    outcome = await agent.run(
        FleetOpsRequest(query="inspect", environment_id="demo"), context
    )

    assert [message.role.value for message in outcome.state.messages] == [
        "user", "assistant", "tool", "assistant"
    ]
    assert llm.requests[1].messages[-1].role.value == "tool"
    assert json.loads(llm.requests[1].messages[-1].content)["directive"] == "continue_reasoning"


@pytest.mark.asyncio
async def test_generic_await_directive_pauses_without_tool_name_branch():
    call = LLMToolCall(id="call-ask", name="test_lookup", arguments_json="{}")
    request = UserInputRequest(question="Which environment?")
    llm = FakeLLM([llm_response(tool_calls=(call,))], capabilities=capabilities())
    agent = make_agent(
        llm,
        FakeToolRuntime(
            [
                ToolOutcome(
                    ToolResult.success("waiting"),
                    ToolDirective.AWAIT_USER_INPUT,
                    request,
                )
            ]
        ),
    )
    context, _ = make_context(spec=spec(agent.tool_names), run_id="await")

    outcome = await agent.run(
        FleetOpsRequest(query="inspect", environment_id="demo"), context
    )

    assert outcome.state.response.status is FleetOpsResponseStatus.NEEDS_USER_INPUT
    assert outcome.state.awaiting_user_input == request
    assert outcome.state.messages[-1].role.value == "tool"


@pytest.mark.asyncio
async def test_admission_rejects_tool_snapshot_mismatch():
    llm = FakeLLM([llm_response(text="unused")], capabilities=capabilities())
    agent = make_agent(llm, FakeToolRuntime([]))
    context, _ = make_context(spec=spec(()), run_id="mismatch")
    with pytest.raises(RuntimeConfigurationError):
        await agent.run(
            FleetOpsRequest(query="question", environment_id="demo"), context
        )
