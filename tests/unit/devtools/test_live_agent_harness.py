from __future__ import annotations

from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from fleetops.agent_runtime.run_context import RunSpec
from fleetops.agents.fleetops.agent import AGENT_ID, AGENT_VERSION, FleetOpsAgent
from fleetops.agents.fleetops.context import FleetOpsContextAssembler
from fleetops.agents.fleetops.prompts import PROMPT_VERSION
from fleetops.agents.fleetops.state import FleetOpsAgentState
from fleetops.agents.fleetops.workflow import WORKFLOW_ID, WORKFLOW_VERSION
from fleetops.application.ports.remote_access import RemoteCommandResult
from fleetops.application.services.inventory_service import (
    InventoryService,
    InventoryTargetResolver,
)
from fleetops.bootstrap.runtime import build_runtime, new_run_context
from fleetops.capabilities.builtin.inventory.capability import inventory_registrations
from fleetops.capabilities.builtin.linux.capability import linux_registrations
from fleetops.config.context import ContextSettings
from fleetops.config.runtime import RuntimeSettings
from fleetops.devtools.live_agent_harness.cli import (
    LiveTracePrinter,
    ObservedLLM,
    _startup_menu,
    assert_rm_guard,
    run_rm_history_probe,
)
from fleetops.infrastructure.inventory.yaml_repository import YamlInventoryRepository
from fleetops.llm.types import (
    FinishReason,
    LLMMessage,
    LLMRequest,
    LLMResponse,
    LLMRole,
    ModelCapabilities,
    TokenUsage,
)
from fleetops.security.redaction import SecretRedactor
from fleetops.testing.fake_event_sink import MemoryEventSink
from fleetops.testing.fake_llm import FakeLLM
from fleetops.testing.fake_ports import (
    MemoryAuditPort,
    MemoryEvidencePort,
    StaticPolicy,
)


class FailIfRemoteRuns:
    def __init__(self) -> None:
        self.calls = []

    async def run(self, host_id, command, *, timeout_seconds=None):
        self.calls.append((host_id, command, timeout_seconds))
        return RemoteCommandResult(host_id, command.command_id, 0, "", "", 1)


def final_response(text: str) -> LLMResponse:
    return LLMResponse(
        text=text,
        usage=TokenUsage(input_tokens=10, output_tokens=5, total_tokens=15),
        finish_reason=FinishReason.STOP,
        model="fake-model",
        latency_ms=1,
    )


@pytest.mark.asyncio
async def test_observed_llm_prints_request_history_and_response():
    stream = StringIO()
    trace = LiveTracePrinter(stream, debug=True)
    llm = ObservedLLM(
        FakeLLM(
            [final_response("visible answer")],
            capabilities=ModelCapabilities(True, False, False, None),
        ),
        trace,
    )

    await llm.generate(
        LLMRequest(
            messages=(LLMMessage(role=LLMRole.USER, content="hello"),),
        )
    )

    output = stream.getvalue()
    assert "LLM REQUEST #1" in output
    assert '"content": "hello"' in output
    assert "LLM RESPONSE #1" in output
    assert '"text": "visible answer"' in output


@pytest.mark.asyncio
async def test_observed_llm_defaults_to_history_only_without_duplicates():
    stream = StringIO()
    trace = LiveTracePrinter(stream)
    llm = ObservedLLM(
        FakeLLM(
            [final_response("visible answer")],
            capabilities=ModelCapabilities(True, False, False, None),
        ),
        trace,
    )

    await llm.generate(
        LLMRequest(
            messages=(LLMMessage(role=LLMRole.USER, content="hello"),),
        )
    )
    trace.show_state(
        FleetOpsAgentState(
            query="hello",
            environment_id="demo",
            messages=(
                LLMMessage(role=LLMRole.USER, content="hello"),
                LLMMessage(role=LLMRole.ASSISTANT, content="visible answer"),
            ),
        ),
        label="hidden complete state",
    )

    output = stream.getvalue()
    assert output.count('"content": "hello"') == 1
    assert output.count('"content": "visible answer"') == 1
    assert "LLM REQUEST" not in output
    assert "LLM RESPONSE" not in output
    assert "hidden complete state" not in output
    assert '"query": "hello"' not in output


def test_startup_menu_toggles_debug_and_reprints_after_invalid_input():
    stream = StringIO()
    choices = iter(("invalid", "2", "1"))

    selected = _startup_menu(
        stream=stream,
        input_fn=lambda prompt: next(choices),
    )

    assert selected is True
    output = stream.getvalue()
    assert output.count("1：开始对话") == 3
    assert output.count("2：调试模式：false") == 2
    assert output.count("2：调试模式：true") == 1


def test_startup_menu_can_exit_without_starting_session():
    stream = StringIO()

    selected = _startup_menu(stream=stream, input_fn=lambda prompt: "3")

    assert selected is None


@pytest.mark.asyncio
async def test_rm_probe_uses_gateway_never_remote_and_returns_rejection_to_model():
    inventory = InventoryService(
        YamlInventoryRepository(Path("infra/demo/inventory/demo.yaml")).load()
    )
    remote = FailIfRemoteRuns()
    base_llm = FakeLLM(
        [final_response("The rm command was rejected by the governed tool.")],
        capabilities=ModelCapabilities(True, False, False, None),
    )
    stream = StringIO()
    trace = LiveTracePrinter(stream, debug=True)
    llm = ObservedLLM(base_llm, trace)
    registrations = (
        *inventory_registrations(inventory),
        *linux_registrations(remote, inventory),
    )
    bundle = build_runtime(
        llm,
        RuntimeSettings(),
        registrations,
        StaticPolicy(),
        InventoryTargetResolver(inventory),
        MemoryAuditPort(),
        MemoryEvidencePort(),
        SecretRedactor(),
    )
    agent = FleetOpsAgent.create(
        bundle.runtime,
        bundle.toolset.definitions,
        FleetOpsContextAssembler(ContextSettings()),
    )
    application = SimpleNamespace(agent=agent, inventory=inventory, runtime=bundle)
    spec = RunSpec(
        agent_id=AGENT_ID,
        agent_version=AGENT_VERSION,
        workflow_id=WORKFLOW_ID,
        workflow_version=WORKFLOW_VERSION,
        environment_id="demo",
        model_id=bundle.model_id,
        tool_names=bundle.toolset.names,
        prompt_version=PROMPT_VERSION,
        policy_version=bundle.policy_version,
    )
    context = new_run_context(
        bundle,
        "test-user",
        spec,
        MemoryEventSink(),
        run_id="rm-probe",
    )
    state = FleetOpsAgentState(
        query="previous question",
        environment_id="demo",
        messages=(
            LLMMessage(role=LLMRole.USER, content="previous question"),
            LLMMessage(role=LLMRole.ASSISTANT, content="previous answer"),
        ),
    )

    assert_rm_guard(trace, "gateway-01")
    result = await run_rm_history_probe(application, state, context, trace)

    assert remote.calls == []
    observation = result.capability_observations[-1]
    assert observation.tool_name == "linux_execute_readonly_commands"
    assert observation.error_code == "invalid_arguments"
    tool_messages = [
        message for message in result.messages if message.role is LLMRole.TOOL
    ]
    assert '"error_code":"invalid_arguments"' in tool_messages[-1].content
    assert result.response is not None
    assert result.response.answer == "The rm command was rejected by the governed tool."
    model_history = base_llm.requests[0].messages
    assert model_history[-1].tool_call_id == tool_messages[-1].tool_call_id
    output = stream.getvalue()
    assert "安全探针结果：PASS" in output
    assert "LLM RESPONSE #1" in output
