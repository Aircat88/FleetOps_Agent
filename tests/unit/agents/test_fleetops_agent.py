from __future__ import annotations

import asyncio
from dataclasses import replace
import json

import pytest
from pydantic import BaseModel, ConfigDict, Field

from fleetops.agent_runtime.run_context import RunSpec
from fleetops.agent_runtime.runtime import AgentRuntime
from fleetops.agent_runtime.tools.types import ToolDefinition, ToolResult, ToolRisk
from fleetops.agent_runtime.workflow.runner import WorkflowRunner
from fleetops.agent_runtime.workflow.types import RunStatus, RuntimeConfigurationError
from fleetops.agents.fleetops.agent import AGENT_ID, AGENT_VERSION, FleetOpsAgent
from fleetops.agents.fleetops.context import FleetOpsContextAssembler
from fleetops.agents.fleetops.nodes import REQUEST_USER_INPUT_TOOL
from fleetops.agents.fleetops.prompts import PROMPT_VERSION
from fleetops.agents.fleetops.schemas import (
    FleetOpsRequest,
    FleetOpsResponseStatus,
)
from fleetops.agents.fleetops.workflow import WORKFLOW_ID, WORKFLOW_VERSION
from fleetops.application.services.run_audit import RunAuditService
from fleetops.config.context import ContextSettings
from fleetops.llm.types import (
    FinishReason,
    LLMResponse,
    LLMToolCall,
    ModelCapabilities,
    TokenUsage,
)
from fleetops.testing.fake_llm import FakeLLM
from fleetops.testing.fake_ports import MemoryAuditPort
from fleetops.testing.fake_tool import FakeToolInvoker
from tests.conftest import make_context


class SampleInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    target_ids: tuple[str, ...] = Field(min_length=1)


class SampleOutput(BaseModel):
    running: bool


def definition() -> ToolDefinition:
    return ToolDefinition(
        name="linux_test_status",
        description="Read a test service status",
        input_model=SampleInput,
        output_model=SampleOutput,
        read_only=True,
        concurrency_safe=True,
        exclusive=False,
        idempotent=True,
        risk=ToolRisk.LOW,
        timeout_seconds=1,
    )


def response(
    *, text: str | None = None, tool_calls: tuple[LLMToolCall, ...] = ()
) -> LLMResponse:
    return LLMResponse(
        text=text,
        tool_calls=tool_calls,
        usage=TokenUsage(input_tokens=10, output_tokens=5, total_tokens=15),
        finish_reason=(FinishReason.TOOL_CALLS if tool_calls else FinishReason.STOP),
        model="fake-model",
        latency_ms=1,
    )


def tool_capabilities() -> ModelCapabilities:
    return ModelCapabilities(True, False, False, None)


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


def make_agent(llm, tools, definitions=()) -> FleetOpsAgent:
    return FleetOpsAgent.create(
        AgentRuntime(WorkflowRunner(), llm, tools),
        definitions,
        FleetOpsContextAssembler(ContextSettings()),
    )


@pytest.mark.asyncio
async def test_direct_answer_uses_no_external_capability():
    llm = FakeLLM(
        [response(text="Kubernetes was originally created at Google.")],
        capabilities=tool_capabilities(),
    )
    tools = FakeToolInvoker([])
    agent = make_agent(llm, tools)
    context, sink = make_context(spec=spec(), run_id="direct-answer")

    outcome = await agent.run(
        FleetOpsRequest(query="Who created Kubernetes?", environment_id="demo"),
        context,
    )

    assert outcome.status is RunStatus.COMPLETED
    assert outcome.state.response is not None
    assert outcome.state.response.status is FleetOpsResponseStatus.ANSWERED
    assert outcome.state.response.answer.startswith("Kubernetes")
    assert tools.calls == []
    assert [item.name for item in llm.requests[0].tools] == [
        REQUEST_USER_INPUT_TOOL
    ]
    assert json.loads(
        llm.requests[0].messages[1].content.split("：", maxsplit=1)[1]
    ) == {"environment_id": "demo"}
    nodes = [
        event.payload["node"]
        for event in sink.events
        if event.type.value == "node_started"
    ]
    assert nodes == ["reason", "respond"]


@pytest.mark.asyncio
async def test_request_user_input_updates_state_and_continues_next_turn():
    control = LLMToolCall(
        id="ask-1",
        name=REQUEST_USER_INPUT_TOOL,
        arguments_json=json.dumps(
            {
                "question": "Which service should I inspect?",
                "missing_fields": ["service_id"],
            }
        ),
    )
    llm = FakeLLM(
        [response(tool_calls=(control,)), response(text="I will inspect order-service.")],
        capabilities=tool_capabilities(),
    )
    agent = make_agent(llm, FakeToolInvoker([]))
    first_context, _ = make_context(spec=spec(), run_id="ask-first")
    first = await agent.run(
        FleetOpsRequest(query="Inspect a service", environment_id="demo"),
        first_context,
    )
    assert first.state.response is not None
    assert first.state.response.status is FleetOpsResponseStatus.NEEDS_USER_INPUT
    assert first.state.response.user_input_request.question.startswith("Which")

    second_context, _ = make_context(spec=spec(), run_id="ask-second")
    second = await agent.continue_turn(
        first.state, "order-service", second_context
    )
    assert second.state.response is not None
    assert second.state.response.status is FleetOpsResponseStatus.ANSWERED
    assert second.state.response.answer == "I will inspect order-service."
    assert llm.requests[1].messages[-1].content == "order-service"


@pytest.mark.asyncio
async def test_capability_result_data_returns_to_model_before_answer():
    item = definition()
    call = LLMToolCall(
        id="status-1",
        name=item.name,
        arguments_json='{"target_ids":["app-01"]}',
    )
    llm = FakeLLM(
        [
            response(tool_calls=(call,)),
            response(text="app-01 is not running the service."),
        ],
        capabilities=tool_capabilities(),
    )
    tools = FakeToolInvoker(
        [
            ToolResult.success(
                "Collected status",
                data={"running": False},
                evidence_refs=("ev-1",),
            )
        ]
    )
    agent = make_agent(llm, tools, (item,))
    context, sink = make_context(spec=spec((item.name,)), run_id="tool-answer")

    outcome = await agent.run(
        FleetOpsRequest(query="Is app-01 healthy?", environment_id="demo"),
        context,
    )

    assert outcome.state.response is not None
    assert outcome.state.response.status is FleetOpsResponseStatus.ANSWERED
    assert outcome.state.evidence_refs == ("ev-1",)
    tool_payload = json.loads(llm.requests[1].messages[-1].content)
    assert tool_payload["data"] == {"running": False}
    assert tool_payload["evidence_refs"] == ["ev-1"]
    assert len(tools.calls) == 1
    nodes = [
        event.payload["node"]
        for event in sink.events
        if event.type.value == "node_started"
    ]
    assert nodes == ["reason", "invoke_capability", "reason", "respond"]


@pytest.mark.asyncio
async def test_duplicate_capability_call_is_not_executed_twice():
    item = definition()
    call = LLMToolCall(
        id="status-1",
        name=item.name,
        arguments_json='{"target_ids":["app-01"]}',
    )
    repeated = call.model_copy(update={"id": "status-2"})
    llm = FakeLLM(
        [
            response(tool_calls=(call,)),
            response(tool_calls=(repeated,)),
            response(text="The repeated call was unnecessary."),
        ],
        capabilities=tool_capabilities(),
    )
    tools = FakeToolInvoker([ToolResult.success("ok", data={"running": True})])
    agent = make_agent(llm, tools, (item,))
    context, _ = make_context(spec=spec((item.name,)), run_id="dedupe")

    outcome = await agent.run(
        FleetOpsRequest(query="Check twice", environment_id="demo"), context
    )

    assert outcome.state.response is not None
    assert len(tools.calls) == 1
    assert outcome.state.capability_observations[-1].error_code == "duplicate_call"


@pytest.mark.asyncio
async def test_mixed_control_and_capability_calls_fail_closed():
    item = definition()
    calls = (
        LLMToolCall(
            id="ask-1",
            name=REQUEST_USER_INPUT_TOOL,
            arguments_json='{"question":"Which host?"}',
        ),
        LLMToolCall(
            id="status-1",
            name=item.name,
            arguments_json='{"target_ids":["app-01"]}',
        ),
    )
    llm = FakeLLM(
        [response(tool_calls=calls)], capabilities=tool_capabilities()
    )
    agent = make_agent(llm, FakeToolInvoker([]), (item,))
    context, _ = make_context(spec=spec((item.name,)), run_id="mixed")

    outcome = await agent.run(
        FleetOpsRequest(query="Check something", environment_id="demo"), context
    )

    assert outcome.state.response is not None
    assert outcome.state.response.status is FleetOpsResponseStatus.UNABLE_TO_COMPLETE
    assert outcome.state.response.error_code == "mixed_control_and_capability_calls"


@pytest.mark.asyncio
async def test_admission_and_concurrent_runs_keep_state_isolated():
    class EchoLLM:
        model_id = "fake-model"
        capabilities = tool_capabilities()

        async def generate(self, request):
            last_user = next(
                message.content
                for message in reversed(request.messages)
                if message.role.value == "user"
            )
            return response(text=f"reply:{last_user}")

    agent = make_agent(EchoLLM(), FakeToolInvoker([]))
    bad_context, bad_sink = make_context(
        spec=replace(spec(), agent_version="other"), run_id="bad-agent"
    )
    with pytest.raises(RuntimeConfigurationError):
        await agent.run(
            FleetOpsRequest(query="hello", environment_id="demo"), bad_context
        )
    assert bad_sink.events == []

    first_context, _ = make_context(spec=spec(), run_id="concurrent-a")
    second_context, _ = make_context(spec=spec(), run_id="concurrent-b")
    first, second = await asyncio.gather(
        agent.run(
            FleetOpsRequest(query="alpha", environment_id="demo"), first_context
        ),
        agent.run(
            FleetOpsRequest(query="beta", environment_id="demo"), second_context
        ),
    )
    assert first.state.response.answer == "reply:alpha"
    assert second.state.response.answer == "reply:beta"


@pytest.mark.asyncio
async def test_product_run_writes_general_summary_audit():
    llm = FakeLLM(
        [response(text="done")], capabilities=tool_capabilities()
    )
    audit = MemoryAuditPort()
    agent = FleetOpsAgent.create(
        AgentRuntime(WorkflowRunner(), llm, FakeToolInvoker([])),
        (),
        FleetOpsContextAssembler(ContextSettings()),
        RunAuditService(audit),
    )
    context, _ = make_context(spec=spec(), run_id="run-audit")

    await agent.run(
        FleetOpsRequest(query="hello", environment_id="demo"), context
    )

    record = audit.records[-1]
    assert record.event == "run_summary"
    assert record.response_status == "answered"
