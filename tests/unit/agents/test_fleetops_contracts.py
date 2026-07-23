from __future__ import annotations

from dataclasses import replace

import pytest

from fleetops.agent_runtime.runtime import AgentRuntime
from fleetops.agent_runtime.tools.types import (
    ToolErrorCategory,
    ToolErrorInfo,
    ToolResult,
)
from fleetops.agent_runtime.workflow.runner import WorkflowRunner
from fleetops.agent_runtime.workflow.types import RuntimeConfigurationError
from fleetops.agents.fleetops.agent import FleetOpsAgent
from fleetops.agents.fleetops.schemas import FleetOpsRequest
from fleetops.testing.fake_llm import FakeLLM
from fleetops.testing.fake_tool import FakeToolInvoker
from tests.conftest import make_context
from tests.e2e.test_fake_vertical_slice import spec


@pytest.mark.asyncio
async def test_invalid_scope_skips_collection_and_still_produces_report():
    llm = FakeLLM([], model_id="fake-model")
    tools = FakeToolInvoker([])
    agent = FleetOpsAgent.create_fake(AgentRuntime(WorkflowRunner(), llm, tools))
    context, sink = make_context(spec=spec(), run_id="invalid-scope")
    outcome = await agent.run(
        FleetOpsRequest(query="Why is the service down?", environment_id="demo"),
        context,
    )
    assert outcome.state.report is not None
    assert outcome.state.report.target_ids == ()
    assert tools.calls == []
    assert llm.requests == []
    nodes = [e.payload["node"] for e in sink.events if e.type.value == "node_started"]
    assert nodes == ["scope", "report"]


@pytest.mark.asyncio
async def test_collection_failure_is_a_structured_gap_not_an_observation():
    error = ToolErrorInfo(
        "transport_failed",
        ToolErrorCategory.TRANSPORT,
        "Evidence transport failed",
        True,
    )
    tools = FakeToolInvoker([ToolResult.failed(error)])
    llm = FakeLLM([], model_id="fake-model")
    agent = FleetOpsAgent.create_fake(AgentRuntime(WorkflowRunner(), llm, tools))
    context, _ = make_context(spec=spec(), run_id="collection-failed")
    outcome = await agent.run(
        FleetOpsRequest(query="app-01 order-service failed", environment_id="demo"),
        context,
    )
    assert outcome.state.observations == ()
    assert outcome.state.collection_gaps[0].code == "transport_failed"
    assert outcome.state.report is not None
    assert llm.requests == []


@pytest.mark.asyncio
async def test_agent_and_environment_snapshot_mismatch_reject_before_events():
    agent = FleetOpsAgent.create_fake(
        AgentRuntime(WorkflowRunner(), FakeLLM([], model_id="fake-model"), FakeToolInvoker([]))
    )
    bad = replace(spec(), agent_version="other")
    context, sink = make_context(spec=bad, run_id="bad-agent")
    with pytest.raises(RuntimeConfigurationError):
        await agent.run(
            FleetOpsRequest(query="app-01 failed", environment_id="demo"), context
        )
    assert sink.events == []

    context, sink = make_context(spec=spec(), run_id="bad-env")
    with pytest.raises(RuntimeConfigurationError):
        await agent.run(
            FleetOpsRequest(query="app-01 failed", environment_id="prod"), context
        )
    assert sink.events == []
