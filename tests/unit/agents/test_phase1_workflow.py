from __future__ import annotations

import json
from pathlib import Path

import pytest

from fleetops.agent_runtime.run_context import RunSpec
from fleetops.agent_runtime.runtime import AgentRuntime
from fleetops.agent_runtime.tools.types import ToolResult
from fleetops.agent_runtime.workflow.runner import WorkflowRunner
from fleetops.agent_runtime.workflow.types import RunStatus
from fleetops.agents.fleetops.agent import (
    AGENT_ID,
    PHASE1_AGENT_VERSION,
    FleetOpsAgent,
)
from fleetops.agents.fleetops.prompts import PHASE1_PROMPT_VERSION
from fleetops.agents.fleetops.schemas import FleetOpsRequest
from fleetops.agents.fleetops.workflow import (
    PHASE1_WORKFLOW_VERSION,
    WORKFLOW_ID,
)
from fleetops.application.services.diagnosis_audit import DiagnosisAuditService
from fleetops.application.services.inventory_service import InventoryService
from fleetops.context.types import ContextSelectionResult
from fleetops.infrastructure.inventory.yaml_repository import YamlInventoryRepository
from fleetops.llm.types import FinishReason, LLMResponse, TokenUsage
from fleetops.testing.fake_llm import FakeLLM
from fleetops.testing.fake_ports import MemoryAuditPort
from fleetops.testing.fake_tool import FakeToolInvoker
from tests.conftest import make_context


class StubAssembler:
    async def assemble(self, state):
        return ContextSelectionResult((), (), "## Evidence\nvalidated", 10)


def response(payload):
    return LLMResponse(
        text=json.dumps(payload),
        usage=TokenUsage(input_tokens=10, output_tokens=10, total_tokens=20),
        finish_reason=FinishReason.STOP,
        model="fake-model",
        latency_ms=1,
    )


def spec(tool_names):
    return RunSpec(
        agent_id=AGENT_ID,
        agent_version=PHASE1_AGENT_VERSION,
        workflow_id=WORKFLOW_ID,
        workflow_version=PHASE1_WORKFLOW_VERSION,
        environment_id="demo",
        model_id="fake-model",
        tool_names=tool_names,
        prompt_version=PHASE1_PROMPT_VERSION,
        policy_version="test-policy-v1",
    )


@pytest.mark.asyncio
async def test_phase1_explicit_additional_investigation_loop_terminates():
    inventory = InventoryService(
        YamlInventoryRepository(Path("infra/demo/inventory/demo.yaml")).load()
    )
    first = {
        "hypotheses": [
            {
                "cause": "insufficient log window",
                "confidence": 0.4,
                "supporting_evidence_refs": ["ev-1"],
                "opposing_evidence_refs": [],
            }
        ],
        "unknowns": ["Need a wider log window"],
        "recommendations": [],
        "needs_more_evidence": True,
        "additional_checks": [
            {
                "tool_name": "linux.recent_logs",
                "arguments": {
                    "target_ids": ["app-01", "app-02"],
                    "service_id": "order-service",
                    "lines": 200,
                },
                "reason": "Widen the log window",
            }
        ],
    }
    final = {
        "hypotheses": [
            {
                "cause": "service is healthy",
                "confidence": 0.8,
                "supporting_evidence_refs": ["ev-8"],
                "opposing_evidence_refs": ["ev-1"],
            }
        ],
        "unknowns": [],
        "recommendations": ["No remediation is required"],
        "needs_more_evidence": False,
        "additional_checks": [],
    }
    llm = FakeLLM([response(first), response(final)], model_id="fake-model")
    tools = FakeToolInvoker(
        [
            ToolResult.success("ok", evidence_refs=(f"ev-{index}",))
            for index in range(1, 9)
        ]
    )
    runtime = AgentRuntime(WorkflowRunner(), llm, tools)
    audit = MemoryAuditPort()
    agent = FleetOpsAgent.create_phase1(
        runtime, inventory, StubAssembler(), DiagnosisAuditService(audit)
    )
    names = (
        "linux.compare_config",
        "linux.config_summary",
        "linux.connectivity",
        "linux.host_snapshot",
        "linux.port_check",
        "linux.recent_logs",
        "linux.service_status",
    )
    context, sink = make_context(spec=spec(names), run_id="phase1-loop")
    outcome = await agent.run(
        FleetOpsRequest(query="order-service 是否正常？", environment_id="demo"),
        context,
    )
    assert outcome.status is RunStatus.COMPLETED
    assert outcome.state.collection_round == 2
    assert len(tools.calls) == 8
    assert len(llm.requests) == 2
    assert outcome.state.report.hypotheses[0].cause == "service is healthy"
    nodes = [
        event.payload["node"]
        for event in sink.events
        if event.type.value == "node_started"
    ]
    assert nodes == ["scope", "collect", "diagnose", "collect", "diagnose", "report"]
    assert audit.records[-1].event == "diagnosis_summary"
