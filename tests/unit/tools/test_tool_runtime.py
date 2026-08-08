from pathlib import Path
import json

import pytest

from fleetops.application.ports.remote_access import RemoteCommandResult
from fleetops.application.services.inventory_service import (
    InventoryService,
    InventoryTargetResolver,
)
from fleetops.infrastructure.inventory.yaml_repository import YamlInventoryRepository
from fleetops.testing.fake_ports import (
    FakeRedactor,
    MemoryAuditPort,
    MemoryArtifactStore,
    StaticPolicy,
)
from fleetops.tools.builtin.calculator_calculate_expression import CalculatorTool
from fleetops.tools.builtin.fleetops_get_environment_context import GetEnvironmentContextTool
from fleetops.tools.builtin.fleetops_request_user_input import RequestUserInputTool
from fleetops.tools.builtin.linux_execute_readonly_commands import ExecuteReadOnlyCommandsTool
from fleetops.tools.core.registry import ToolRegistry
from fleetops.tools.core.runtime import ToolRuntime
from fleetops.tools.core.types import ToolCallIntent, ToolDirective, ToolStatus
from fleetops.application.services.action_plan_service import ActionPlanService, ApprovalService
from fleetops.application.services.permission_service import FleetOpsPermissionRequestFactory
from fleetops.infrastructure.shell.tree_sitter_bash import TreeSitterBashParser
from tests.conftest import make_context, make_spec


class RecordingRemote:
    def __init__(self) -> None:
        self.calls = []

    async def run(self, host_id, command, *, timeout_seconds=None):
        self.calls.append((host_id, command, timeout_seconds))
        return RemoteCommandResult(host_id, command.command_id, 0, "Linux", "", 2)


def inventory() -> InventoryService:
    return InventoryService(
        YamlInventoryRepository(Path("infra/demo/inventory/demo.yaml")).load()
    )


def build_tools(*tools):
    registry = ToolRegistry()
    for tool in tools:
        registry.register(tool)
    return registry.freeze()


def runtime(registry, source, *, artifacts=None):
    policy = StaticPolicy()
    return ToolRuntime(
        registry,
        policy,
        InventoryTargetResolver(source),
        MemoryAuditPort(),
        artifacts or MemoryArtifactStore(),
        FakeRedactor(),
        environment_id=source.environment_id,
        max_concurrent_tools=4,
        permission_requests=FleetOpsPermissionRequestFactory(
            TreeSitterBashParser(), policy_version=policy.version
        ),
        action_plans=ActionPlanService(),
        approvals=ApprovalService(),
    )


def context(names):
    return make_context(
        spec=make_spec(tool_names=tuple(sorted(names))),
        run_id="tool-runtime",
    )[0]


@pytest.mark.asyncio
async def test_environment_tool_uses_same_runtime_without_remote_or_artifacts():
    source = inventory()
    artifacts = MemoryArtifactStore()
    registry = build_tools(GetEnvironmentContextTool(source))
    outcome = (
        await runtime(registry, source, artifacts=artifacts).invoke_many(
            (ToolCallIntent("env", "fleetops_get_environment_context", "{}"),),
            context(registry.snapshot().names),
        )
    )[0]

    assert outcome.result.status is ToolStatus.SUCCESS
    assert outcome.directive is ToolDirective.CONTINUE_REASONING
    assert outcome.result.data["environment"]["id"] == "demo"
    assert artifacts.entries == []


@pytest.mark.asyncio
async def test_calculator_uses_same_runtime_without_remote_access():
    source = inventory()
    remote = RecordingRemote()
    registry = build_tools(CalculatorTool())
    outcome = (
        await runtime(registry, source).invoke_many(
            (
                ToolCallIntent(
                    "calculate",
                    "calculator_calculate_expression",
                    json.dumps({"expression": "sqrt(81) + 2 ^ 3"}),
                ),
            ),
            context(registry.snapshot().names),
        )
    )[0]

    assert outcome.result.status is ToolStatus.SUCCESS
    assert outcome.directive is ToolDirective.CONTINUE_REASONING
    assert outcome.result.data == {
        "expression": "sqrt(81) + 2 ^ 3",
        "result": "17",
    }
    assert remote.calls == []


@pytest.mark.asyncio
async def test_calculator_invalid_expression_returns_governed_failure():
    source = inventory()
    registry = build_tools(CalculatorTool())
    outcome = (
        await runtime(registry, source).invoke_many(
            (
                ToolCallIntent(
                    "calculate",
                    "calculator_calculate_expression",
                    json.dumps({"expression": "1 / 0"}),
                ),
            ),
            context(registry.snapshot().names),
        )
    )[0]

    assert outcome.result.status is ToolStatus.FAILED
    assert outcome.result.error.code == "invalid_arguments"
    assert outcome.directive is ToolDirective.CONTINUE_REASONING


def command_arguments(argv=("uname", "-a")):
    return json.dumps(
        {
            "target_ids": ["gateway-01"],
            "commands": [
                {
                    "command_id": "host_info",
                    "purpose": "read host information",
                    "target_ids": ["gateway-01"],
                    "argv": list(argv),
                    "timeout_seconds": 5,
                }
            ],
        }
    )


@pytest.mark.asyncio
async def test_host_tool_resolves_inventory_executes_and_persists_artifact():
    source = inventory()
    remote = RecordingRemote()
    artifacts = MemoryArtifactStore()
    registry = build_tools(ExecuteReadOnlyCommandsTool(remote))
    outcome = (
        await runtime(registry, source, artifacts=artifacts).invoke_many(
            (ToolCallIntent("cmd", "linux_execute_readonly_commands", command_arguments()),),
            context(registry.snapshot().names),
        )
    )[0]

    assert outcome.result.status is ToolStatus.SUCCESS
    assert remote.calls[0][0] == "gateway-01"
    assert len(artifacts.entries) == 1
    assert outcome.result.artifact_refs == (artifacts.entries[0]["ref"],)


@pytest.mark.asyncio
async def test_dangerous_command_is_denied_before_remote_access():
    source = inventory()
    remote = RecordingRemote()
    registry = build_tools(ExecuteReadOnlyCommandsTool(remote))
    outcome = (
        await runtime(registry, source).invoke_many(
            (ToolCallIntent("rm", "linux_execute_readonly_commands", command_arguments(("rm", "-rf", "/tmp/x"))),),
            context(registry.snapshot().names),
        )
    )[0]

    assert outcome.result.status is ToolStatus.DENIED
    assert outcome.result.error.code == "command_not_allowed"
    assert outcome.directive is ToolDirective.CONTINUE_REASONING
    assert remote.calls == []


@pytest.mark.asyncio
async def test_unknown_or_invisible_tool_fails_closed_without_dynamic_import():
    source = inventory()
    registry = build_tools(GetEnvironmentContextTool(source))
    outcome = (
        await runtime(registry, source).invoke_many(
            (ToolCallIntent("fake", "linux_host_snapshot", "{}"),),
            context(registry.snapshot().names),
        )
    )[0]
    assert outcome.result.status is ToolStatus.DENIED
    assert outcome.result.error.code == "tool_not_visible"
    assert outcome.directive is ToolDirective.CONTINUE_REASONING


@pytest.mark.asyncio
async def test_suspending_tool_must_be_exclusive_before_any_handler_executes():
    source = inventory()
    registry = build_tools(RequestUserInputTool(), GetEnvironmentContextTool(source))
    outcomes = await runtime(registry, source).invoke_many(
        (
            ToolCallIntent(
                "ask",
                "fleetops_request_user_input",
                json.dumps({"question": "Which host?"}),
            ),
            ToolCallIntent("env", "fleetops_get_environment_context", "{}"),
        ),
        context(registry.snapshot().names),
    )

    assert len(outcomes) == 2
    assert all(item.result.status is ToolStatus.DENIED for item in outcomes)
    assert all(item.result.error.code == "mixed_suspending_or_effectful_tools" for item in outcomes)
    assert all(item.directive is ToolDirective.CONTINUE_REASONING for item in outcomes)
