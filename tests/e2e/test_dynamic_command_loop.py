from __future__ import annotations

import json
from pathlib import Path

import pytest

from fleetops.agent_runtime.events import RuntimeEventType
from fleetops.agent_runtime.run_context import RunSpec
from fleetops.agent_runtime.workflow.types import RunStatus
from fleetops.agents.fleetops.agent import AGENT_ID, AGENT_VERSION, FleetOpsAgent
from fleetops.agents.fleetops.context import FleetOpsContextAssembler
from fleetops.agents.fleetops.prompts import PROMPT_VERSION
from fleetops.agents.fleetops.schemas import FleetOpsRequest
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
from fleetops.infrastructure.inventory.yaml_repository import YamlInventoryRepository
from fleetops.llm.types import (
    FinishReason,
    LLMResponse,
    LLMRole,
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


HOST_IDS = ("gateway-01", "app-01", "app-02", "data-01")


class RecordingRemote:
    def __init__(self) -> None:
        self.calls = []

    async def run(self, host_id, command, *, timeout_seconds=None):
        self.calls.append((host_id, command, timeout_seconds))
        rendered = " ".join(command.argv)
        return RemoteCommandResult(
            host_id=host_id,
            command_id=command.command_id,
            exit_status=0,
            stdout=f"{host_id}: {rendered}\n",
            stderr="",
            duration_ms=2,
        )


def response(
    *, text: str | None = None, tool_calls: tuple[LLMToolCall, ...] = ()
) -> LLMResponse:
    return LLMResponse(
        text=text,
        tool_calls=tool_calls,
        usage=TokenUsage(input_tokens=20, output_tokens=10, total_tokens=30),
        finish_reason=(FinishReason.TOOL_CALLS if tool_calls else FinishReason.STOP),
        model="fake-model",
        latency_ms=1,
    )


@pytest.mark.asyncio
async def test_inventory_then_dynamic_commands_then_answer_preserves_full_history():
    inventory = InventoryService(
        YamlInventoryRepository(Path("infra/demo/inventory/demo.yaml")).load()
    )
    remote = RecordingRemote()
    command_arguments = json.dumps(
        {
            "target_ids": list(HOST_IDS),
            "commands": [
                {
                    "command_id": "gateway_kernel",
                    "purpose": "read gateway kernel identity",
                    "target_ids": ["gateway-01"],
                    "argv": ["uname", "-a"],
                    "timeout_seconds": 10,
                },
                {
                    "command_id": "app_01_memory",
                    "purpose": "read app-01 memory facts",
                    "target_ids": ["app-01"],
                    "argv": ["cat", "/proc/meminfo"],
                    "timeout_seconds": 10,
                },
                {
                    "command_id": "app_02_disk",
                    "purpose": "read app-02 root filesystem usage",
                    "target_ids": ["app-02"],
                    "argv": ["df", "-Pk", "/"],
                    "timeout_seconds": 10,
                },
                {
                    "command_id": "data_uptime",
                    "purpose": "read data node uptime",
                    "target_ids": ["data-01"],
                    "argv": ["cat", "/proc/uptime"],
                    "timeout_seconds": 10,
                },
            ],
        },
        separators=(",", ":"),
    )
    llm = FakeLLM(
        (
            response(
                tool_calls=(
                    LLMToolCall(
                        id="inventory-1",
                        name="inventory_list_hosts",
                        arguments_json="{}",
                    ),
                )
            ),
            response(
                tool_calls=(
                    LLMToolCall(
                        id="commands-1",
                        name="linux_execute_readonly_commands",
                        arguments_json=command_arguments,
                    ),
                )
            ),
            response(text="已按 Inventory 中的四台主机汇总基础信息。"),
        ),
        capabilities=ModelCapabilities(True, False, False, None),
    )
    registrations = (
        *inventory_registrations(inventory),
        *linux_registrations(remote, inventory),
    )
    audit = MemoryAuditPort()
    evidence = MemoryEvidencePort()
    bundle = build_runtime(
        llm,
        RuntimeSettings(),
        registrations,
        StaticPolicy(),
        InventoryTargetResolver(inventory),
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
            query="请实际调查当前环境每台容器的基础信息。",
            environment_id="demo",
        ),
        context,
    )

    assert outcome.status is RunStatus.COMPLETED
    assert outcome.state.response is not None
    assert outcome.state.response.answer == "已按 Inventory 中的四台主机汇总基础信息。"
    assert [item.tool_name for item in outcome.state.capability_observations] == [
        "inventory_list_hosts",
        "linux_execute_readonly_commands",
    ]
    assert outcome.state.evidence_refs == ("ev-1", "ev-2")
    assert [(item[0], item[1].argv) for item in remote.calls] == [
        ("gateway-01", ("uname", "-a")),
        ("app-01", ("cat", "/proc/meminfo")),
        ("app-02", ("df", "-Pk", "/")),
        ("data-01", ("cat", "/proc/uptime")),
    ]

    assert len(llm.requests) == 3
    for request in llm.requests:
        names = {tool.name for tool in request.tools}
        assert "inventory_list_hosts" in names
        assert "linux_execute_readonly_commands" in names
        assert all("." not in name and "-" not in name for name in names)

    second_history = llm.requests[1].messages
    assert second_history[-2].role is LLMRole.ASSISTANT
    assert second_history[-2].tool_calls[0].name == "inventory_list_hosts"
    assert second_history[-1].role is LLMRole.TOOL
    assert second_history[-1].tool_call_id == "inventory-1"
    assert json.loads(second_history[-1].content)["data"]["hosts"][0]["id"] == "gateway-01"

    third_history = llm.requests[2].messages
    assert third_history[-2].role is LLMRole.ASSISTANT
    assert third_history[-2].tool_calls[0].name == "linux_execute_readonly_commands"
    saved_arguments = json.loads(third_history[-2].tool_calls[0].arguments_json)
    assert saved_arguments["commands"][0]["argv"] == ["uname", "-a"]
    assert third_history[-1].role is LLMRole.TOOL
    assert third_history[-1].tool_call_id == "commands-1"
    command_result = json.loads(third_history[-1].content)
    assert command_result["data"]["results"][0]["stdout"].startswith("gateway-01:")

    node_sequence = [
        event.payload["node"]
        for event in sink.events
        if event.type is RuntimeEventType.NODE_STARTED
    ]
    assert node_sequence == [
        "reason",
        "invoke_capability",
        "reason",
        "invoke_capability",
        "reason",
        "respond",
    ]
