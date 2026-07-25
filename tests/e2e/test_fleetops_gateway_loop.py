from __future__ import annotations

import json

import pytest
from pydantic import BaseModel, ConfigDict, Field

from fleetops.agent_runtime.run_context import RunSpec
from fleetops.agent_runtime.tools.invoker import ToolHandlerOutput
from fleetops.agent_runtime.tools.types import (
    ToolDefinition,
    ToolRegistration,
    ToolRisk,
)
from fleetops.agent_runtime.workflow.types import RunStatus
from fleetops.agents.fleetops.agent import AGENT_ID, AGENT_VERSION, FleetOpsAgent
from fleetops.agents.fleetops.context import FleetOpsContextAssembler
from fleetops.agents.fleetops.prompts import PROMPT_VERSION
from fleetops.agents.fleetops.schemas import FleetOpsRequest
from fleetops.agents.fleetops.workflow import WORKFLOW_ID, WORKFLOW_VERSION
from fleetops.application.ports.audit import AuditEvent
from fleetops.bootstrap.runtime import build_runtime, new_run_context
from fleetops.config.context import ContextSettings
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


class CalculateInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    left: int
    right: int


class CalculateOutput(BaseModel):
    result: int


async def calculate(request: CalculateInput, execution) -> ToolHandlerOutput:
    del execution
    result = request.left * request.right
    return ToolHandlerOutput(
        data={"result": result},
        model_text=f"The governed result is {result}.",
    )


class LocalTargetResolver:
    async def resolve(self, definition, validated_input, run):
        del definition, validated_input, run
        return ("local-demo",)


def registration() -> ToolRegistration:
    return ToolRegistration(
        ToolDefinition(
            name="demo_multiply",
            description="Multiply two explicit integers",
            input_model=CalculateInput,
            output_model=CalculateOutput,
            read_only=True,
            concurrency_safe=True,
            exclusive=False,
            idempotent=True,
            risk=ToolRisk.LOW,
            timeout_seconds=1,
        ),
        calculate,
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


@pytest.mark.asyncio
async def test_fleetops_agent_uses_the_real_gateway_pipeline():
    item = registration()
    call = LLMToolCall(
        id="multiply-1",
        name=item.definition.name,
        arguments_json='{"left":23,"right":17}',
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
        (item,),
        StaticPolicy(),
        LocalTargetResolver(),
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
    agent = FleetOpsAgent.create(
        bundle.runtime,
        bundle.toolset.definitions,
        FleetOpsContextAssembler(ContextSettings()),
    )

    outcome = await agent.run(
        FleetOpsRequest(
            query="Use the governed capability for 23 times 17.",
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
    assert evidence.entries[0]["data"]["result"] == 391
    tool_payload = json.loads(fake_llm.requests[1].messages[-1].content)
    assert tool_payload["data"]["result"] == 391
    assert tool_payload["evidence_refs"] == ["ev-1"]
    assert context.budget.llm_calls == 2
    assert context.budget.tool_calls == 1
