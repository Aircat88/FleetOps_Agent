from __future__ import annotations

import json
import os
from pathlib import Path
import re

import pytest

from fleetops.agent_runtime.run_context import RunSpec
from fleetops.agent_runtime.workflow.types import RunStatus
from fleetops.agents.fleetops.agent import AGENT_ID, AGENT_VERSION
from fleetops.agents.fleetops.prompts import DIAGNOSIS_PROMPT_VERSION
from fleetops.agents.fleetops.schemas import FleetOpsRequest
from fleetops.agents.fleetops.workflow import DIAGNOSIS_WORKFLOW_VERSION, WORKFLOW_ID
from fleetops.bootstrap.diagnosis import (
    build_diagnosis_application,
    new_diagnosis_context,
)
from fleetops.config.diagnosis import DiagnosisSettings
from fleetops.llm.types import (
    FinishReason,
    LLMResponse,
    ModelCapabilities,
    TokenUsage,
)


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("FLEETOPS_RUN_SSH_INTEGRATION") != "1",
        reason="set FLEETOPS_RUN_SSH_INTEGRATION=1 with the Docker demo running",
    ),
]


class EvidenceCitingLLM:
    model_id = "fake-diagnosis-model"
    capabilities = ModelCapabilities(False, False, False, None)

    async def generate(self, request):
        references = tuple(
            dict.fromkeys(
                re.findall(r"evidence://[a-zA-Z0-9_-]+/[0-9a-f]{64}", request.messages[-1].content)
            )
        )
        assert references
        payload = {
            "hypotheses": [
                {
                    "cause": "The observed order-service instances are healthy",
                    "confidence": 0.9,
                    "supporting_evidence_refs": [references[0]],
                    "opposing_evidence_refs": list(references[1:2]),
                }
            ],
            "unknowns": [],
            "recommendations": ["No remediation is required"],
            "needs_more_evidence": False,
            "additional_checks": [],
        }
        return LLMResponse(
            text=json.dumps(payload),
            usage=TokenUsage(input_tokens=100, output_tokens=50, total_tokens=150),
            finish_reason=FinishReason.STOP,
            model=self.model_id,
            latency_ms=1,
        )


@pytest.mark.asyncio
async def test_real_four_node_read_only_diagnosis(tmp_path):
    settings = DiagnosisSettings(
        inventory_path=Path("infra/demo/inventory/demo.yaml"),
        evidence_root=tmp_path / "evidence",
        audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl",
    )
    application = build_diagnosis_application(
        EvidenceCitingLLM(), diagnosis_settings=settings
    )
    spec = RunSpec(
        agent_id=AGENT_ID,
        agent_version=AGENT_VERSION,
        workflow_id=WORKFLOW_ID,
        workflow_version=DIAGNOSIS_WORKFLOW_VERSION,
        environment_id="demo",
        model_id=application.runtime.model_id,
        tool_names=application.runtime.toolset.names,
        prompt_version=DIAGNOSIS_PROMPT_VERSION,
        policy_version=application.runtime.policy_version,
    )
    context = new_diagnosis_context(
        application, actor_id="integration-test", spec=spec, run_id="ssh-e2e"
    )
    try:
        outcome = await application.agent.run(
            FleetOpsRequest(
                query="order-service 当前是否正常？", environment_id="demo"
            ),
            context,
        )
    finally:
        await application.close()
    assert outcome.status is RunStatus.COMPLETED
    assert outcome.state.target_ids == ("app-01", "app-02")
    assert len(outcome.state.evidence_refs) == 7
    assert outcome.state.report.hypotheses
    assert [item.status for item in outcome.state.report.health_assessments] == [
        "healthy",
        "healthy",
    ]
    comparison = next(
        item
        for item in outcome.state.observations
        if item["tool"] == "linux.compare_config"
    )
    assert comparison["data"]["consistent"] is True
    audit_lines = settings.audit_path.read_text(encoding="utf-8").splitlines()
    assert json.loads(audit_lines[-1])["event"] == "diagnosis_summary"
    assert settings.trace_path.is_file()
