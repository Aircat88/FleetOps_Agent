from pathlib import Path
import json
from datetime import datetime, timezone
from types import MappingProxyType
from types import SimpleNamespace
import asyncio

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
from fleetops.tools.builtin.local_execute_command import LocalExecuteCommandTool
from fleetops.tools.core.registry import ToolRegistry
from fleetops.tools.core.runtime import ToolRuntime
from fleetops.tools.core.types import (
    SessionAuthorizationDecision,
    ToolCallIntent,
    ToolStatus,
)
from fleetops.agents.fleetops.tool_calls import DispatchPhase, ToolCallRecord, ToolCallStatus
from fleetops.application.services.permission_service import FleetOpsPermissionRequestFactory
from fleetops.application.ports.local_execution import (
    LocalExecutionSettingsSnapshot,
    LocalProcessObservation,
    LocalProcessStatus,
    ParsedCommandElement,
    ParsedCommandSegment,
    ParsedLocalCommand,
)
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


def runtime(registry, source, *, artifacts=None, session_authorizer=None):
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
        session_authorizer=session_authorizer,
    )


def context(names):
    return make_context(
        spec=make_spec(tool_names=tuple(sorted(names))),
        run_id="tool-runtime",
    )[0]


class FailureHistoryPersistence:
    def __init__(self, calls, *, workspace_root=None):
        self.calls = tuple(calls)
        self.finished = []
        self.workspace_root = workspace_root

    async def list_tool_calls(self, session_id):
        del session_id
        return self.calls

    async def finish_tool_call(self, session_id, source_call_id, **values):
        self.finished.append((session_id, source_call_id, values))
        return True

    async def mark_tool_call_running(self, session_id, source_call_id, **values):
        del session_id, source_call_id, values
        return True

    async def mark_adapter_started(self, session_id, source_call_id, **values):
        del session_id, source_call_id, values
        return True

    async def get_session(self, session_id):
        del session_id
        return SimpleNamespace(
            actor_id="actor-1", workspace_root=self.workspace_root,
        )


def tool_call(call_id, arguments, *, error=None, tool_name="calculator_calculate_expression"):
    now = datetime.now(timezone.utc)
    return ToolCallRecord(
        part_id=f"part-{call_id}", session_id="session-1",
        source_run_id="run-1", source_message_id="message-1",
        root_user_message_id="root-1", source_call_id=call_id,
        tool_name=tool_name,
        arguments=MappingProxyType(dict(arguments)),
        arguments_digest="a" * 64,
        status=ToolCallStatus.FAILED if error else ToolCallStatus.PROPOSED,
        effect_kind="none", dispatch_phase=DispatchPhase.NOT_CLAIMED,
        dispatch_token=None, operation_run_id=None, operation_call_id=None,
        prepared_action_id=None, prepared_action_hash=None, interaction_id=None,
        approval_id=None, authorization_id=None, grant_id=None, receipt_id=None,
        verification_fact_ids=(), result=None, error=error, artifact_ids=(),
        created_at=now, started_at=None, completed_at=now if error else None,
    )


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
async def test_readonly_host_tool_is_denied_by_the_frozen_session_scope_before_ssh():
    class CrossProjectScopeAuthorizer:
        async def authorize(self, *_args, **_kwargs):
            return SessionAuthorizationDecision.DENY

    source = inventory()
    remote = RecordingRemote()
    registry = build_tools(ExecuteReadOnlyCommandsTool(remote))
    outcome = (
        await runtime(
            registry,
            source,
            session_authorizer=CrossProjectScopeAuthorizer(),
        ).invoke_many(
            (ToolCallIntent("cross-project", "linux_execute_readonly_commands", command_arguments()),),
            context(registry.snapshot().names),
        )
    )[0]

    assert outcome.result.status is ToolStatus.DENIED
    assert outcome.result.error.code == "session_scope_denied"
    assert remote.calls == []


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
    assert all(item.result.status is ToolStatus.FAILED for item in outcomes)
    assert all(item.result.error.code == "mixed_suspending_or_effectful_tools" for item in outcomes)


@pytest.mark.asyncio
async def test_failed_history_mapping_proxy_does_not_break_next_prepare():
    source = inventory()
    registry = build_tools(CalculatorTool())
    previous_error = {
        "retry_policy": "after_input_change",
        "failed_precondition": "tool_input_schema",
        "required_change": "Change the expression.",
    }
    persistence = FailureHistoryPersistence((
        tool_call("previous", {"expression": "bad"}, error=previous_error),
        tool_call("current", {"expression": "2 + 2"}),
    ))
    policy = StaticPolicy()
    tools = ToolRuntime(
        registry, policy, InventoryTargetResolver(source), MemoryAuditPort(),
        MemoryArtifactStore(), FakeRedactor(), environment_id=source.environment_id,
        max_concurrent_tools=4,
        permission_requests=FleetOpsPermissionRequestFactory(
            TreeSitterBashParser(), policy_version=policy.version
        ),
        persistence=persistence,
    )
    run = context(registry.snapshot().names)
    run.session_id = "session-1"
    run.session_revision = 1

    outcome = (await tools.invoke_many((ToolCallIntent(
        "current", "calculator_calculate_expression",
        json.dumps({"expression": "2 + 2"}),
    ),), run))[0]

    assert outcome.result.status is ToolStatus.SUCCESS
    assert outcome.result.data["result"] == "4"


@pytest.mark.asyncio
async def test_prepare_failure_reports_exact_stage_and_safe_detail():
    class BrokenPersistence(FailureHistoryPersistence):
        async def list_tool_calls(self, session_id):
            del session_id
            raise TypeError("history serializer mismatch")

    source = inventory()
    registry = build_tools(CalculatorTool())
    policy = StaticPolicy()
    tools = ToolRuntime(
        registry, policy, InventoryTargetResolver(source), MemoryAuditPort(),
        MemoryArtifactStore(), FakeRedactor(), environment_id=source.environment_id,
        max_concurrent_tools=4,
        permission_requests=FleetOpsPermissionRequestFactory(
            TreeSitterBashParser(), policy_version=policy.version
        ),
        persistence=BrokenPersistence(()),
    )
    run = context(registry.snapshot().names)
    run.session_id = "session-1"
    run.session_revision = 1

    outcome = (await tools.invoke_many((ToolCallIntent(
        "current", "calculator_calculate_expression",
        json.dumps({"expression": "2 + 2"}),
    ),), run))[0]

    assert outcome.result.status is ToolStatus.FAILED
    assert outcome.result.error.code == "tool_prepare_unexpected_exception"
    assert outcome.result.error.stage == "failed_precondition_check"
    assert "history serializer mismatch" in outcome.result.summary
    assert outcome.result.error.correlation_id == (
        "current:failed_precondition_check:TypeError"
    )


class CountingLocalParser:
    parser_id = "test-powershell"
    parser_version = "1"

    def __init__(self):
        self.calls = 0

    def parse(self, command_text):
        self.calls += 1
        elements = tuple(
            ParsedCommandElement(text=value, ast_type="StringConstantExpressionAst")
            for value in command_text.split()
        )
        return ParsedLocalCommand(
            parser_id=self.parser_id, parser_version=self.parser_version,
            commands=(ParsedCommandSegment(
                elements=elements, invocation_operator="Unknown",
            ),), token_kinds=(),
        )


class ConcurrentLocalExecution:
    def __init__(self):
        self.active = 0
        self.max_active = 0
        self.started = []

    async def start(self, execution):
        self.started.append(execution)
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        await asyncio.sleep(0.02)
        self.active -= 1
        return LocalProcessObservation(
            status=LocalProcessStatus.EXITED, exit_code=0, stdout="ok",
        )


@pytest.mark.asyncio
async def test_dynamic_local_read_batch_preflights_once_and_runs_concurrently(tmp_path):
    source = inventory()
    execution = ConcurrentLocalExecution()
    parser = CountingLocalParser()
    registry = build_tools(LocalExecuteCommandTool(execution))
    policy = StaticPolicy()
    arguments = (
        {"action": "start", "command_text": "Get-Command python"},
        {"action": "start", "command_text": "Get-Command java"},
    )
    records = tuple(
        tool_call(f"local-{index}", value, tool_name="local_execute_command")
        for index, value in enumerate(arguments)
    )
    persistence = FailureHistoryPersistence(records, workspace_root=str(tmp_path))
    tools = ToolRuntime(
        registry, policy, InventoryTargetResolver(source), MemoryAuditPort(),
        MemoryArtifactStore(), FakeRedactor(), environment_id=source.environment_id,
        max_concurrent_tools=4,
        permission_requests=FleetOpsPermissionRequestFactory(
            TreeSitterBashParser(), policy_version=policy.version,
            local_command_parser=parser,
            local_execution_settings=LocalExecutionSettingsSnapshot(
                observe_window_ms=10, global_timeout_ms=1000,
                pending_output_limit_chars=1000, tail_output_limit_chars=1000,
                doom_loop_threshold=2, termination_grace_ms=100,
            ),
        ),
        persistence=persistence,
    )
    run = context(registry.snapshot().names)
    run.session_id = "session-1"
    run.session_revision = 1
    run.workspace_root = str(tmp_path)

    outcomes = await tools.invoke_many(tuple(
        ToolCallIntent(f"local-{index}", "local_execute_command", json.dumps(value))
        for index, value in enumerate(arguments)
    ), run)

    assert all(item.result.status is ToolStatus.SUCCESS for item in outcomes)
    assert parser.calls == 2
    assert execution.max_active == 2
    assert all(item.analysis.completeness.value == "complete" for item in execution.started)


@pytest.mark.asyncio
async def test_dynamic_local_unknown_batch_is_rejected_before_execution(tmp_path):
    source = inventory()
    execution = ConcurrentLocalExecution()
    parser = CountingLocalParser()
    registry = build_tools(LocalExecuteCommandTool(execution))
    policy = StaticPolicy()
    tools = ToolRuntime(
        registry, policy, InventoryTargetResolver(source), MemoryAuditPort(),
        MemoryArtifactStore(), FakeRedactor(), environment_id=source.environment_id,
        max_concurrent_tools=4,
        permission_requests=FleetOpsPermissionRequestFactory(
            TreeSitterBashParser(), policy_version=policy.version,
            local_command_parser=parser,
            local_execution_settings=LocalExecutionSettingsSnapshot(
                observe_window_ms=10, global_timeout_ms=1000,
                pending_output_limit_chars=1000, tail_output_limit_chars=1000,
                doom_loop_threshold=2, termination_grace_ms=100,
            ),
        ),
    )
    run = context(registry.snapshot().names)
    run.session_id = "session-1"
    run.session_revision = 1
    run.workspace_root = str(tmp_path)
    arguments = {"action": "start", "command_text": "fixture-runtime --version"}

    outcomes = await tools.invoke_many((
        ToolCallIntent("unknown-1", "local_execute_command", json.dumps(arguments)),
        ToolCallIntent("unknown-2", "local_execute_command", json.dumps(arguments)),
    ), run)

    assert all(item.result.error.code == "mixed_suspending_or_effectful_tools" for item in outcomes)
    assert execution.started == []
