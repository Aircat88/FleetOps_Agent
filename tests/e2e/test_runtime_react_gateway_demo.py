from __future__ import annotations

import json

import pytest

from examples.agents.runtime_react.agent import (
    AGENT_ID,
    AGENT_VERSION,
    RuntimeReActAgent,
)
from examples.agents.runtime_react.calculator import calculator_registration
from examples.agents.runtime_react.demo_tools import DemoTargetResolver
from examples.agents.runtime_react.prompts import PROMPT_VERSION
from examples.agents.runtime_react.schemas import ReactChatRequest
from examples.agents.runtime_react.workflow import WORKFLOW_ID, WORKFLOW_VERSION
from fleetops.agent_runtime.run_context import RunSpec
from fleetops.agent_runtime.workflow.types import RunStatus
from fleetops.application.ports.audit import AuditEvent
from fleetops.bootstrap.runtime import build_runtime, new_run_context
from fleetops.config.runtime import RuntimeSettings
from fleetops.llm.types import (
    FinishReason,
    LLMResponse,
    LLMToolCall,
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


def response(
    *, text: str | None = None, tool_calls: tuple[LLMToolCall, ...] = ()
) -> LLMResponse:
    return LLMResponse(
        text=text,
        tool_calls=tool_calls,
        usage=TokenUsage(input_tokens=10, output_tokens=5, total_tokens=15),
        finish_reason=(
            FinishReason.TOOL_CALLS if tool_calls else FinishReason.STOP
        ),
        model="fake-model",
        latency_ms=1,
    )


@pytest.mark.asyncio
async def test_runtime_react_demo_uses_the_real_tool_gateway_pipeline():
    registration = calculator_registration()
    call = LLMToolCall(
        id="calc-1",
        name=registration.definition.name,
        arguments_json='{"expression":"23*17"}',
    )
    fake_llm = FakeLLM(
        [
            response(tool_calls=(call,)),
            response(text="The governed calculator reports 391."),
        ],
        capabilities=ModelCapabilities(True, False, False, None),
    )
    audit = MemoryAuditPort()
    evidence = MemoryEvidencePort()
    bundle = build_runtime(
        fake_llm,
        RuntimeSettings(),
        (registration,),
        StaticPolicy(),
        DemoTargetResolver(),
        audit,
        evidence,
        SecretRedactor(),
    )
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
    sink = MemoryEventSink()
    context = new_run_context(bundle, "test-user", spec, sink)
    agent = RuntimeReActAgent.create(
        bundle.runtime, bundle.toolset.definitions
    )

    outcome = await agent.run(
        ReactChatRequest(
            query="Use the calculator for 23 times 17.",
            environment_id="demo",
        ),
        context,
    )

    assert outcome.status is RunStatus.COMPLETED
    assert outcome.state.response is not None
    assert outcome.state.response.answer == "The governed calculator reports 391."
    assert outcome.state.response.evidence_refs == ("ev-1",)
    assert [record.event for record in audit.records] == [
        AuditEvent.PROPOSED,
        AuditEvent.STARTED,
        AuditEvent.COMPLETED,
    ]
    assert evidence.entries[0]["target_ids"] == ("local-demo",)
    assert evidence.entries[0]["data"]["result"] == 391.0
    tool_message = fake_llm.requests[1].messages[-1]
    assert tool_message.role.value == "tool"
    tool_payload = json.loads(tool_message.content)
    assert tool_payload["status"] == "success"
    assert tool_payload["evidence_refs"] == ["ev-1"]
    assert context.budget.llm_calls == 2
    assert context.budget.tool_calls == 1
    nodes = [
        event.payload["node"]
        for event in sink.events
        if event.type.value == "node_started"
    ]
    assert nodes == ["reason", "act", "reason", "finalize"]
