from __future__ import annotations

import json

import pytest
from pydantic import BaseModel, ConfigDict, Field

from fleetops.agent_runtime.run_context import RunSpec
from fleetops.agent_runtime.tools.invoker import ToolHandlerOutput
from fleetops.agent_runtime.tools.types import ToolDefinition, ToolRegistration, ToolRisk
from fleetops.agents.fleetops.agent import AGENT_ID, AGENT_VERSION, FleetOpsAgent
from fleetops.agents.fleetops.context import FleetOpsContextAssembler
from fleetops.agents.fleetops.nodes import REQUEST_USER_INPUT_TOOL
from fleetops.agents.fleetops.prompts import PROMPT_VERSION
from fleetops.agents.fleetops.session_service import FleetOpsSessionService
from fleetops.agents.fleetops.workflow import WORKFLOW_ID, WORKFLOW_VERSION
from fleetops.application.ports.session_repository import SessionStatus
from fleetops.application.services.run_audit import RunAuditService
from fleetops.bootstrap.runtime import build_runtime, new_run_context
from fleetops.config.context import ContextSettings
from fleetops.config.runtime import RuntimeSettings
from fleetops.infrastructure.session.in_memory import InMemorySessionRepository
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


class ServiceInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    service_name: str = Field(min_length=1)


class ServiceOutput(BaseModel):
    healthy: bool


async def inspect_service(request: ServiceInput, execution) -> ToolHandlerOutput:
    del execution
    return ToolHandlerOutput(
        data={"healthy": True},
        model_text=f"{request.service_name} is healthy",
    )


class LocalTargetResolver:
    async def resolve(self, definition, validated_input, run):
        del definition, validated_input, run
        return ("local-demo",)


def registration() -> ToolRegistration:
    return ToolRegistration(
        ToolDefinition(
            name="demo_inspect_service",
            description="Inspect one named demo service",
            input_model=ServiceInput,
            output_model=ServiceOutput,
            read_only=True,
            concurrency_safe=True,
            exclusive=False,
            idempotent=True,
            risk=ToolRisk.LOW,
            timeout_seconds=1,
        ),
        inspect_service,
    )


def response(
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


@pytest.mark.asyncio
async def test_user_answer_continues_one_session_through_real_gateway():
    item = registration()
    ask = LLMToolCall(
        id="ask-service",
        name=REQUEST_USER_INPUT_TOOL,
        arguments_json=json.dumps({"question": "Which service?"}),
    )
    inspect = LLMToolCall(
        id="inspect-service",
        name=item.definition.name,
        arguments_json=json.dumps({"service_name": "order-service"}),
    )
    llm = FakeLLM(
        [
            response(tool_calls=(ask,)),
            response(tool_calls=(inspect,)),
            response(text="order-service is healthy."),
        ],
        capabilities=ModelCapabilities(True, False, False, None),
    )
    audit = MemoryAuditPort()
    evidence = MemoryEvidencePort()
    bundle = build_runtime(
        llm,
        RuntimeSettings(),
        (item,),
        StaticPolicy(),
        LocalTargetResolver(),
        audit,
        evidence,
        SecretRedactor(),
    )
    agent = FleetOpsAgent.create(
        bundle.runtime,
        bundle.toolset.definitions,
        FleetOpsContextAssembler(ContextSettings()),
        RunAuditService(audit),
    )
    sink = MemoryEventSink()

    def spec_factory(environment_id: str) -> RunSpec:
        return RunSpec(
            agent_id=AGENT_ID,
            agent_version=AGENT_VERSION,
            workflow_id=WORKFLOW_ID,
            workflow_version=WORKFLOW_VERSION,
            environment_id=environment_id,
            model_id=bundle.model_id,
            tool_names=bundle.toolset.names,
            prompt_version=PROMPT_VERSION,
            policy_version=bundle.policy_version,
        )

    service = FleetOpsSessionService(
        agent=agent,
        repository=InMemorySessionRepository(),
        run_spec_factory=spec_factory,
        context_factory=lambda actor, spec, session_id: new_run_context(
            bundle, actor, spec, sink
        ),
        audit=audit,
    )

    first = await service.start_session(
        query="Inspect a service",
        environment_id="demo",
        actor_id="operator-1",
    )
    second = await service.submit_message(
        session_id=first.session_id,
        user_input="order-service",
        actor_id="operator-1",
        expected_revision=first.revision,
    )

    assert first.session_status is SessionStatus.AWAITING_USER_INPUT
    assert second.session_status is SessionStatus.OPEN
    assert second.response.answer == "order-service is healthy."
    assert first.session_id == second.session_id
    assert first.run_id != second.run_id
    assert len(evidence.entries) == 1
    assert evidence.entries[0]["run_id"] == second.run_id
    assert llm.requests[1].messages[-1].content == "order-service"
    session_runs = [record for record in audit.records if record.event == "session_run"]
    run_summaries = [record for record in audit.records if record.event == "run_summary"]
    assert [record.run_id for record in session_runs] == [
        first.run_id,
        second.run_id,
    ]
    assert [record.run_id for record in run_summaries] == [
        first.run_id,
        second.run_id,
    ]
