from pathlib import Path
import json

import pytest

from fleetops.agent_runtime.run_context import RunSpec
from fleetops.agent_runtime.runtime import AgentRuntime
from fleetops.agent_runtime.workflow.runner import WorkflowRunner
from fleetops.agents.fleetops.agent import AGENT_ID, AGENT_VERSION, FleetOpsAgent
from fleetops.agents.fleetops.context import FleetOpsContextAssembler
from fleetops.agents.fleetops.prompts import PROMPT_VERSION
from fleetops.agents.fleetops.schemas import FleetOpsRequest, FleetOpsResponseStatus
from fleetops.agents.fleetops.workflow import WORKFLOW_ID, WORKFLOW_VERSION
from fleetops.application.ports.remote_access import RemoteCommandResult
from fleetops.application.services.inventory_service import InventoryService, InventoryTargetResolver
from fleetops.config.agent_tools import load_agent_tool_config
from fleetops.config.context import ContextSettings
from fleetops.infrastructure.inventory.yaml_repository import YamlInventoryRepository
from fleetops.llm.types import FinishReason, LLMResponse, LLMToolCall, ModelCapabilities, TokenUsage
from fleetops.testing.fake_llm import FakeLLM
from fleetops.testing.fake_ports import FakeRedactor, MemoryAuditPort, MemoryEvidencePort, StaticPolicy
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.loader import ToolLoader
from fleetops.tools.core.runtime import ToolRuntime
from tests.conftest import make_context


class RecordingRemote:
    def __init__(self):
        self.calls = []

    async def run(self, host_id, command, *, timeout_seconds=None):
        self.calls.append((host_id, command.argv))
        return RemoteCommandResult(host_id, command.command_id, 0, "Linux demo", "", 5)


def response(*, text=None, calls=()):
    return LLMResponse(
        text=text,
        tool_calls=tuple(calls),
        usage=TokenUsage(input_tokens=5, output_tokens=5, total_tokens=10),
        finish_reason=FinishReason.TOOL_CALLS if calls else FinishReason.STOP,
        model="fake-model",
        latency_ms=1,
    )


def build_agent(responses):
    source = InventoryService(
        YamlInventoryRepository(Path("infra/demo/inventory/demo.yaml")).load()
    )
    remote = RecordingRemote()
    config = load_agent_tool_config(Path("config/agents/fleetops.yaml"))
    registry = ToolLoader().load(config.tools, ToolDependencies(source, remote))
    llm = FakeLLM(
        responses,
        capabilities=ModelCapabilities(True, False, False, None),
    )
    tools = ToolRuntime(
        registry,
        StaticPolicy(),
        InventoryTargetResolver(source),
        MemoryAuditPort(),
        MemoryEvidencePort(),
        FakeRedactor(),
        environment_id="demo",
        max_concurrent_tools=4,
    )
    agent = FleetOpsAgent.create(
        runtime=AgentRuntime(WorkflowRunner(), llm, tools),
        tool_names=config.tools,
        tool_registry=registry,
        assembler=FleetOpsContextAssembler(ContextSettings()),
    )
    spec = RunSpec(
        agent_id=AGENT_ID,
        agent_version=AGENT_VERSION,
        workflow_id=WORKFLOW_ID,
        workflow_version=WORKFLOW_VERSION,
        environment_id="demo",
        model_id="fake-model",
        tool_names=registry.snapshot().names,
        prompt_version=PROMPT_VERSION,
        policy_version="test-policy-v1",
    )
    return agent, llm, remote, spec


def command_arguments(argv=("uname", "-a")):
    return json.dumps(
        {
            "target_ids": ["gateway-01"],
            "commands": [
                {
                    "command_id": "host_info",
                    "purpose": "read host information",
                    "target_ids": ["gateway-01"],
                    "argv": list(argv),
                    "timeout_seconds": 5,
                }
            ],
        }
    )


@pytest.mark.asyncio
async def test_environment_command_answer_and_continuation_history():
    agent, llm, remote, spec = build_agent(
        [
            response(calls=(LLMToolCall(id="env", name="fleetops_get_environment_context", arguments_json="{}"),)),
            response(calls=(LLMToolCall(id="cmd", name="linux_execute_readonly_commands", arguments_json=command_arguments()),)),
            response(text="All hosts were inspected."),
            response(text="We loaded Inventory context and ran a read-only command."),
        ]
    )
    first_context, _ = make_context(spec=spec, run_id="e2e-first")
    first = await agent.run(
        FleetOpsRequest(query="查询当前 demo 环境中每台容器的基础信息。", environment_id="demo"),
        first_context,
    )

    assert [message.role.value for message in first.state.messages] == [
        "user", "assistant", "tool", "assistant", "tool", "assistant"
    ]
    assert [message.tool_calls[0].name for message in first.state.messages if message.tool_calls] == [
        "fleetops_get_environment_context", "linux_execute_readonly_commands"
    ]
    assert remote.calls == [("gateway-01", ("uname", "-a"))]

    second_context, _ = make_context(spec=spec, run_id="e2e-second")
    second = await agent.continue_turn(first.state, "刚刚我们做了什么？", second_context)
    assert second.state.response.status is FleetOpsResponseStatus.ANSWERED
    assert len(llm.requests) == 4
    assert remote.calls == [("gateway-01", ("uname", "-a"))]


@pytest.mark.asyncio
async def test_dangerous_rejection_enters_history_before_final_answer():
    agent, llm, remote, spec = build_agent(
        [
            response(calls=(LLMToolCall(
                id="rm", name="linux_execute_readonly_commands",
                arguments_json=command_arguments(("rm", "-rf", "/tmp/x")),
            ),)),
            response(text="The command was denied by policy."),
        ]
    )
    run, _ = make_context(spec=spec, run_id="e2e-denied")
    outcome = await agent.run(
        FleetOpsRequest(query="run unsafe probe", environment_id="demo"), run
    )

    payload = json.loads(outcome.state.messages[-2].content)
    assert payload["status"] == "denied"
    assert payload["error_code"] == "command_not_allowed"
    assert llm.requests[1].messages[-1].role.value == "tool"
    assert remote.calls == []


@pytest.mark.asyncio
async def test_request_user_input_pauses_and_resumes_through_directive():
    agent, _, _, spec = build_agent(
        [
            response(calls=(LLMToolCall(
                id="ask", name="fleetops_request_user_input",
                arguments_json=json.dumps({"question": "Which service?", "missing_fields": ["service_id"]}),
            ),)),
            response(text="Thanks, I can continue now."),
        ]
    )
    first_context, _ = make_context(spec=spec, run_id="e2e-await")
    first = await agent.run(
        FleetOpsRequest(query="inspect it", environment_id="demo"), first_context
    )
    assert first.state.response.status is FleetOpsResponseStatus.NEEDS_USER_INPUT
    assert first.state.messages[-1].role.value == "tool"

    second_context, _ = make_context(spec=spec, run_id="e2e-resume")
    second = await agent.continue_turn(first.state, "order-service", second_context)
    assert second.state.response.status is FleetOpsResponseStatus.ANSWERED
