from __future__ import annotations

import asyncio
import json

import pytest

from fleetops.agent_runtime.budgets import BudgetLimits
from fleetops.agent_runtime.run_context import RunSpec
from fleetops.agent_runtime.runtime import AgentRuntime
from fleetops.agent_runtime.tools.types import ToolCallIntent, ToolResult
from fleetops.agent_runtime.workflow.runner import WorkflowRunner
from fleetops.agent_runtime.workflow.types import RunStatus
from fleetops.agents.fleetops.agent import AGENT_ID, FAKE_AGENT_VERSION, FleetOpsAgent
from fleetops.agents.fleetops.prompts import FAKE_PROMPT_VERSION
from fleetops.agents.fleetops.schemas import DiagnosisReport, FleetOpsRequest
from fleetops.agents.fleetops.workflow import FAKE_WORKFLOW_VERSION, WORKFLOW_ID
from fleetops.interfaces.cli import run_fake_diagnosis
from fleetops.llm.types import (
    FinishReason,
    LLMResponse,
    ModelCapabilities,
    TokenUsage,
)
from fleetops.testing.fake_event_sink import MemoryEventSink
from fleetops.testing.fake_llm import FakeLLM
from fleetops.testing.fake_tool import FakeToolInvoker
from tests.conftest import make_context


def response(evidence_ref="ev-1", *, text=None):
    return LLMResponse(
        text=text
        or json.dumps(
            {
                "hypotheses": [
                    {
                        "cause": "systemd service stopped",
                        "confidence": 0.9,
                        "supporting_evidence_refs": [evidence_ref],
                        "opposing_evidence_refs": [],
                    }
                ],
                "unknowns": ["Why the service stopped remains unknown."],
                "recommendations": ["Inspect the service journal."],
            }
        ),
        usage=TokenUsage(input_tokens=10, output_tokens=10, total_tokens=20),
        finish_reason=FinishReason.STOP,
        model="fake-model",
        latency_ms=1,
    )


def spec() -> RunSpec:
    return RunSpec(
        agent_id=AGENT_ID,
        agent_version=FAKE_AGENT_VERSION,
        workflow_id=WORKFLOW_ID,
        workflow_version=FAKE_WORKFLOW_VERSION,
        environment_id="demo",
        model_id="fake-model",
        tool_names=("linux.service_status",),
        prompt_version=FAKE_PROMPT_VERSION,
        policy_version="test-policy-v1",
    )


@pytest.mark.asyncio
async def test_fixed_fake_vertical_slice_runs_scope_collect_diagnose_report():
    fake_llm = FakeLLM([response()], model_id="fake-model")
    fake_tool = FakeToolInvoker(
        [
            ToolResult.success(
                "service inactive",
                data={"active": False, "exit_code": 1},
                evidence_refs=("ev-1",),
            )
        ]
    )
    runtime = AgentRuntime(WorkflowRunner(), fake_llm, fake_tool)
    agent = FleetOpsAgent.create_fake(runtime)
    context, sink = make_context(spec=spec(), run_id="run-e2e")
    outcome = await agent.run(
        FleetOpsRequest(
            query="app-01 的 order-service 为什么不可用？", environment_id="demo"
        ),
        context,
    )
    assert outcome.status is RunStatus.COMPLETED
    assert isinstance(outcome.state.report, DiagnosisReport)
    report = outcome.state.report
    assert report.target_ids == ("app-01",)
    assert report.hypotheses[0].cause == "systemd service stopped"
    assert report.evidence_refs == ("ev-1",)
    assert report.unknowns
    assert len(fake_tool.calls) == 1
    assert len(fake_llm.requests) == 1
    nodes = [
        event.payload["node"]
        for event in sink.events
        if event.type.value == "node_started"
    ]
    assert nodes == ["scope", "collect", "diagnose", "report"]
    assert [event.sequence for event in sink.events] == list(
        range(1, len(sink.events) + 1)
    )


@pytest.mark.asyncio
async def test_invalid_model_json_takes_explicit_report_branch_without_retry():
    fake_llm = FakeLLM([response(text="```json\n{}\n```")], model_id="fake-model")
    fake_tool = FakeToolInvoker(
        [ToolResult.success("inactive", data={"active": False}, evidence_refs=("ev-1",))]
    )
    agent = FleetOpsAgent.create_fake(AgentRuntime(WorkflowRunner(), fake_llm, fake_tool))
    context, sink = make_context(spec=spec(), run_id="run-invalid")
    outcome = await agent.run(
        FleetOpsRequest(query="app-01 order-service failed", environment_id="demo"),
        context,
    )
    assert outcome.status is RunStatus.COMPLETED
    assert outcome.state.diagnosis_error_code == "invalid_model_output"
    assert outcome.state.report is not None
    assert any("invalid" in item for item in outcome.state.report.unknowns)
    assert len(fake_llm.requests) == 1
    diagnose_event = next(
        event
        for event in sink.events
        if event.type.value == "node_completed" and event.payload["node"] == "diagnose"
    )
    assert diagnose_event.payload["route"] == "invalid_model_output"


@pytest.mark.asyncio
async def test_model_cannot_cite_evidence_outside_current_run():
    fake_llm = FakeLLM([response("ev-from-another-run")], model_id="fake-model")
    fake_tool = FakeToolInvoker(
        [ToolResult.success("inactive", data={"active": False}, evidence_refs=("ev-1",))]
    )
    agent = FleetOpsAgent.create_fake(AgentRuntime(WorkflowRunner(), fake_llm, fake_tool))
    context, _ = make_context(spec=spec(), run_id="run-bad-citation")
    outcome = await agent.run(
        FleetOpsRequest(query="APP-01 ORDER-service failed", environment_id="demo"),
        context,
    )
    assert outcome.state.target_ids == ("app-01",)
    assert outcome.state.diagnosis_error_code == "invalid_model_output"
    assert outcome.state.hypotheses == ()


class PerRunToolInvoker:
    def __init__(self):
        self.refs = {}

    async def invoke(self, intent: ToolCallIntent, context):
        del intent
        context.budget.consume_tool_call()
        ref = f"ev-{context.run_id}"
        self.refs[context.run_id] = ref
        return ToolResult.success("inactive", data={"active": False}, evidence_refs=(ref,))


class ProjectionLLM:
    model_id = "fake-model"
    capabilities = ModelCapabilities(False, False, False, None)

    async def generate(self, request):
        projection = json.loads(request.messages[-1].content)
        return response(projection["evidence_refs"][0])


@pytest.mark.asyncio
async def test_same_agent_concurrent_runs_do_not_share_state_budget_events_or_evidence():
    tool = PerRunToolInvoker()
    agent = FleetOpsAgent.create_fake(AgentRuntime(WorkflowRunner(), ProjectionLLM(), tool))
    context_a, sink_a = make_context(spec=spec(), run_id="a")
    context_b, sink_b = make_context(spec=spec(), run_id="b")
    request_a = FleetOpsRequest(query="app-01 order-service failed", environment_id="demo")
    request_b = FleetOpsRequest(query="app-02 order-service failed", environment_id="demo")
    outcome_a, outcome_b = await asyncio.gather(
        agent.run(request_a, context_a), agent.run(request_b, context_b)
    )
    assert outcome_a.state.report.evidence_refs == ("ev-a",)
    assert outcome_b.state.report.evidence_refs == ("ev-b",)
    assert outcome_a.state.target_ids == ("app-01",)
    assert outcome_b.state.target_ids == ("app-02",)
    assert context_a.budget is not context_b.budget
    assert {event.run_id for event in sink_a.events} == {"a"}
    assert {event.run_id for event in sink_b.events} == {"b"}


@pytest.mark.asyncio
async def test_cli_boundary_returns_pydantic_report_offline():
    report = await run_fake_diagnosis(
        "app-01 的 order-service 为什么不可用？", "demo"
    )
    assert isinstance(report, DiagnosisReport)
    assert report.evidence_refs == ("ev-1",)
