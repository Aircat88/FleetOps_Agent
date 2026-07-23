from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from fleetops.agent_runtime.run_context import RunSpec
from fleetops.agent_runtime.workflow.types import RunStatus
from fleetops.agents.fleetops.agent import AGENT_ID, AGENT_VERSION
from fleetops.agents.fleetops.prompts import PROMPT_VERSION
from fleetops.agents.fleetops.schemas import FleetOpsRequest, FleetOpsResponseStatus
from fleetops.agents.fleetops.workflow import WORKFLOW_ID, WORKFLOW_VERSION
from fleetops.bootstrap.application import (
    build_fleetops_application,
    new_fleetops_context,
)
from fleetops.config.application import FleetOpsSettings
from fleetops.llm.types import (
    FinishReason,
    LLMResponse,
    LLMToolCall,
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


def response(
    *, text: str | None = None, tool_calls: tuple[LLMToolCall, ...] = ()
) -> LLMResponse:
    return LLMResponse(
        text=text,
        tool_calls=tool_calls,
        usage=TokenUsage(input_tokens=50, output_tokens=20, total_tokens=70),
        finish_reason=(FinishReason.TOOL_CALLS if tool_calls else FinishReason.STOP),
        model="fake-fleetops-model",
        latency_ms=1,
    )


class ScriptedFleetOpsLLM:
    model_id = "fake-fleetops-model"
    capabilities = ModelCapabilities(True, False, False, None)

    def __init__(self) -> None:
        self._responses = iter(
            (
                response(
                    tool_calls=(
                        LLMToolCall(
                            id="topology-1",
                            name="inventory.get_service_topology",
                            arguments_json='{"service_id":"order-service"}',
                        ),
                    )
                ),
                response(
                    tool_calls=(
                        LLMToolCall(
                            id="status-1",
                            name="linux.service_status",
                            arguments_json=(
                                '{"target_ids":["app-01","app-02"],'
                                '"service_id":"order-service"}'
                            ),
                        ),
                        LLMToolCall(
                            id="port-1",
                            name="linux.port_check",
                            arguments_json=(
                                '{"target_ids":["app-01","app-02"],'
                                '"service_id":"order-service"}'
                            ),
                        ),
                    )
                ),
                response(text="order-service is healthy on app-01 and app-02."),
            )
        )

    async def generate(self, request):
        del request
        return next(self._responses)


@pytest.mark.asyncio
async def test_real_four_node_governed_agent_loop(tmp_path):
    settings = FleetOpsSettings(
        inventory_path=Path("infra/demo/inventory/demo.yaml"),
        evidence_root=tmp_path / "evidence",
        audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl",
    )
    application = build_fleetops_application(
        ScriptedFleetOpsLLM(), application_settings=settings
    )
    spec = RunSpec(
        agent_id=AGENT_ID,
        agent_version=AGENT_VERSION,
        workflow_id=WORKFLOW_ID,
        workflow_version=WORKFLOW_VERSION,
        environment_id="demo",
        model_id=application.runtime.model_id,
        tool_names=application.runtime.toolset.names,
        prompt_version=PROMPT_VERSION,
        policy_version=application.runtime.policy_version,
    )
    context = new_fleetops_context(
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
    assert outcome.state.response is not None
    assert outcome.state.response.status is FleetOpsResponseStatus.ANSWERED
    assert len(outcome.state.evidence_refs) == 3
    assert [item.tool_name for item in outcome.state.capability_observations] == [
        "inventory.get_service_topology",
        "linux.service_status",
        "linux.port_check",
    ]
    audit_lines = settings.audit_path.read_text(encoding="utf-8").splitlines()
    assert json.loads(audit_lines[-1])["event"] == "run_summary"
    assert settings.trace_path.is_file()
