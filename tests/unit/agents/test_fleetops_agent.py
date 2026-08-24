from __future__ import annotations

import asyncio
from dataclasses import replace
import json

import pytest

from fleetops.agent_runtime.runtime import AgentRuntime
from fleetops.agent_runtime.events import RuntimeEventType
from fleetops.agents.fleetops.agent import AGENT_ID, AGENT_VERSION, FleetOpsAgent
from fleetops.agents.fleetops.context import FleetOpsContextAssembler
from fleetops.agents.fleetops.prompts import PROMPT_VERSION
from fleetops.agents.fleetops.schemas import FleetOpsRequest, FleetOpsResponseStatus
from fleetops.agents.fleetops.workflow import WORKFLOW_ID, WORKFLOW_VERSION
from fleetops.application.services.run_audit import RunAuditService
from fleetops.config.context import ContextSettings
from fleetops.llm.types import FinishReason, LLMResponse, LLMToolCall, ModelCapabilities
from fleetops.testing.fake_llm import FakeLLM
from fleetops.testing.fake_ports import MemoryAuditPort
from fleetops.testing.fake_tool import FakeToolRuntime
from fleetops.tools.core.registry import ToolRegistry
from tests.conftest import make_context, make_spec


def _completion(outcome: str = "informational", answer: str = "done") -> LLMResponse:
    return LLMResponse(
        tool_calls=(LLMToolCall(
            id="completion", name="fleetops_submit_completion",
            arguments_json=json.dumps({"outcome": outcome, "answer": answer}),
        ),),
        finish_reason=FinishReason.TOOL_CALLS, model="fake-model", latency_ms=1,
    )


def _agent(
    responses: tuple[LLMResponse, ...], *, run_audit: RunAuditService | None = None
):
    registry = ToolRegistry().freeze()
    llm = FakeLLM(
        responses, model_id="fake-model",
        capabilities=ModelCapabilities(True, False, True, 128_000),
    )
    agent = FleetOpsAgent.create(
        AgentRuntime(None, llm), (), registry, FakeToolRuntime(()),
        FleetOpsContextAssembler(ContextSettings()), run_audit=run_audit,
    )
    spec = make_spec(
        model_id="fake-model", tool_snapshot=(), workflow_id=WORKFLOW_ID,
        workflow_version=WORKFLOW_VERSION,
    )
    spec = spec.__class__(
        agent_id=AGENT_ID, agent_version=AGENT_VERSION,
        workflow_id=WORKFLOW_ID, workflow_version=WORKFLOW_VERSION,
        environment_id="demo", model_id="fake-model", tool_snapshot=(),
        prompt_version=PROMPT_VERSION, policy_version=spec.policy_version,
    )
    return agent, llm, spec


@pytest.mark.asyncio
async def test_structured_completion_is_the_only_success_boundary():
    agent, llm, spec = _agent((
        LLMResponse(text="premature", finish_reason=FinishReason.STOP,
                    model="fake-model", latency_ms=1),
        _completion(answer="final"),
    ))
    context, _ = make_context(spec=spec)
    outcome = await agent.run(FleetOpsRequest(query="answer", environment_id="demo"), context)

    assert outcome.state.response is not None
    assert outcome.state.response.status is FleetOpsResponseStatus.ANSWERED
    assert outcome.state.response.answer == "final"
    assert len(llm.requests) == 2
    correction = tuple(
        item for item in llm.requests[1].messages
        if item.content and "completion_blocked" in item.content
    )
    assert len(correction) == 1
    assert correction[0].role.value == "system"


@pytest.mark.asyncio
async def test_completion_protocol_failure_is_bounded_to_one_correction():
    plain = LLMResponse(
        text="premature", finish_reason=FinishReason.STOP,
        model="fake-model", latency_ms=1,
    )
    agent, llm, spec = _agent((plain, plain))
    context, _ = make_context(spec=spec)

    outcome = await agent.run(
        FleetOpsRequest(query="answer", environment_id="demo"), context
    )

    assert outcome.state.response is not None
    assert outcome.state.response.status is FleetOpsResponseStatus.UNABLE_TO_COMPLETE
    assert outcome.state.response.error_code == "completion_protocol_failed"
    assert len(llm.requests) == 2


@pytest.mark.asyncio
async def test_trusted_environment_is_injected_as_system_context():
    agent, llm, spec = _agent((_completion(),))
    context, _ = make_context(spec=spec)
    context = replace(context, workspace_root="D:/workspace")

    await agent.run(
        FleetOpsRequest(query="answer", environment_id="demo"),
        context,
    )

    trusted = tuple(
        item for item in llm.requests[0].messages
        if item.content and item.content.startswith("<trusted_environment>")
    )
    assert len(trusted) == 1
    assert trusted[0].role.value == "system"
    assert "environment_id: demo" in (trusted[0].content or "")
    assert "workspace_root: D:/workspace" in (trusted[0].content or "")


@pytest.mark.asyncio
async def test_completion_cannot_share_a_response_with_domain_tool_calls():
    mixed = LLMResponse(
        tool_calls=(
            LLMToolCall(id="completion", name="fleetops_submit_completion",
                        arguments_json=json.dumps({"outcome": "informational", "answer": "bad"})),
            LLMToolCall(id="other", name="unknown_tool", arguments_json="{}"),
        ), finish_reason=FinishReason.TOOL_CALLS, model="fake-model", latency_ms=1,
    )
    agent, llm, spec = _agent((mixed, _completion(answer="safe")))
    context, _ = make_context(spec=spec)
    outcome = await agent.run(FleetOpsRequest(query="answer", environment_id="demo"), context)

    assert outcome.state.response is not None
    assert outcome.state.response.answer == "safe"
    assert len(llm.requests) == 2


@pytest.mark.asyncio
async def test_single_agent_loop_records_product_run_summary():
    audit = MemoryAuditPort()
    agent, _, spec = _agent(
        (_completion(answer="audited"),), run_audit=RunAuditService(audit)
    )
    context, _ = make_context(spec=spec)

    outcome = await agent.run(
        FleetOpsRequest(query="answer", environment_id="demo"), context
    )

    summaries = [record for record in audit.records if record.event == "run_summary"]
    assert len(summaries) == 1
    assert summaries[0].run_id == context.run_id
    assert summaries[0].status == outcome.status.value
    assert summaries[0].response_status == FleetOpsResponseStatus.ANSWERED.value


@pytest.mark.asyncio
async def test_single_agent_loop_emits_cancelled_once_and_propagates():
    agent, _, spec = _agent((_completion(answer="unused"),))
    context, sink = make_context(spec=spec)
    context.cancellation.cancel()

    with pytest.raises(asyncio.CancelledError):
        await agent.run(
            FleetOpsRequest(query="cancel", environment_id="demo"), context
        )

    assert [
        event.type for event in sink.events
        if event.type is RuntimeEventType.RUN_CANCELLED
    ] == [RuntimeEventType.RUN_CANCELLED]
