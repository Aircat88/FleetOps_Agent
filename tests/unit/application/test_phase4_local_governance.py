from __future__ import annotations

import json
from pathlib import Path

import pytest

from fleetops.application.ports.policy import (
    CapabilityProtocol,
    PolicyDecision,
    PolicyDisposition,
)
from fleetops.application.services.action_plan_service import (
    ActionPlanService,
    ApprovalError,
    ApprovalService,
    LocalCallApprovalSubject,
)
from fleetops.application.services.deny_patterns import DenyPatternMatcher
from fleetops.application.services.inventory_service import (
    InventoryService,
    InventoryTargetResolver,
)
from fleetops.application.ports.local_execution import (
    LocalEffect,
    LocalExecutionAction,
    LocalExecutionSettingsSnapshot,
    LocalRetentionScope,
    verify_local_execution_digest,
)
from fleetops.application.services.local_execution import normalize_local_execution
from fleetops.application.services.local_process_service import LocalExecutionService
from fleetops.application.services.permission_service import (
    FleetOpsPermissionRequestFactory,
    FleetOpsPolicy,
)
from fleetops.config.policy import load_deny_patterns
from fleetops.infrastructure.inventory.yaml_repository import YamlInventoryRepository
from fleetops.infrastructure.local.process_executor import WindowsLocalProcessDriver
from fleetops.infrastructure.shell.powershell_ast import PowerShellAstParser
from fleetops.infrastructure.shell.tree_sitter_bash import TreeSitterBashParser
from fleetops.testing.fake_ports import (
    FakeRedactor,
    MemoryAuditPort,
    MemoryEvidencePort,
)
from fleetops.tools.builtin.local_execute_command import (
    LocalExecuteCommandTool,
    LocalExecuteInput,
)
from fleetops.tools.core.registry import ToolRegistry
from fleetops.tools.core.runtime import ToolRuntime
from fleetops.tools.core.types import ToolCallIntent, ToolDirective, ToolStatus
from tests.conftest import make_context, make_spec


def local_settings(
    *, observe_window_ms: int = 8_000, global_timeout_ms: int = 300_000
) -> LocalExecutionSettingsSnapshot:
    return LocalExecutionSettingsSnapshot(
        observe_window_ms=observe_window_ms,
        global_timeout_ms=global_timeout_ms,
        pending_output_limit_chars=256_000,
        tail_output_limit_chars=1_000_000,
        doom_loop_threshold=8,
        termination_grace_ms=3_000,
    )


def local_request(
    command: str,
    cwd: Path,
    workspace: Path,
    *,
    action=None,
    process_id=None,
    settings: LocalExecutionSettingsSnapshot | None = None,
):
    value = LocalExecuteInput(
        command_text=command,
        working_directory=str(cwd),
        action=action,
        process_id=process_id,
    )
    return FleetOpsPermissionRequestFactory(
        TreeSitterBashParser(),
        policy_version="test",
        local_command_parser=PowerShellAstParser(),
        local_execution_settings=settings or local_settings(),
    ).build(
        actor_id="operator",
        environment_id="demo",
        protocol=CapabilityProtocol.LOCAL_SHELL,
        target_ids=(),
        validated_input=value,
        read_only=False,
        risk="medium",
        timeout_seconds=300,
        concurrency_safe=False,
        tool_name="local_execute_command",
        tool_schema_hash="0" * 64,
        workspace_root=str(workspace),
        session_id="session-1",
        source_run_id="run-1",
        source_call_id="call-1",
    )


def local_policy() -> FleetOpsPolicy:
    config = load_deny_patterns(Path("config/policies/deny_patterns.yaml"))
    return FleetOpsPolicy(
        "demo",
        environment_kind="test",
        local_deny_matcher=DenyPatternMatcher.from_config(config, target="local"),
    )


def test_every_frozen_execution_field_is_digest_bound(tmp_path):
    execution = local_request(
        "Write-Output safe",
        tmp_path,
        tmp_path,
    ).local_execution
    assert execution is not None
    assert execution.parsed_command is not None
    mutations = {
        "schema_version": "frozen-local-execution-v2",
        "action": LocalExecutionAction.OBSERVE,
        "shell_dialect": "cmd",
        "original_command": "Write-Output changed",
        "parsed_command": execution.parsed_command.model_copy(
            update={"diagnostics": ("changed",)}
        ),
        "canonical_cwd": str(tmp_path / "changed"),
        "analysis": execution.analysis.model_copy(
            update={"reason_codes": execution.analysis.reason_codes + ("changed",)}
        ),
        "session_id": "session-2",
        "source_run_id": "run-2",
        "source_call_id": "call-2",
        "retention_scope": LocalRetentionScope.SESSION,
        "process_id": "proc-1234567890123456",
        "settings": execution.settings.model_copy(
            update={"global_timeout_ms": execution.settings.global_timeout_ms + 1}
        ),
        "parser_id": "changed-parser",
        "parser_version": "changed-version",
        "policy_version": "changed-policy",
        "executor_version": "changed-executor",
        "execution_digest": "f" * 64,
    }
    assert set(mutations) == set(type(execution).model_fields)
    assert verify_local_execution_digest(execution)
    for field_name, changed_value in mutations.items():
        mutated = execution.model_copy(update={field_name: changed_value})
        assert not verify_local_execution_digest(mutated), field_name


@pytest.mark.parametrize(
    ("command", "effects", "disposition"),
    (
        ("Set-Content -Path x.txt -Value ok", {LocalEffect.WORKSPACE_WRITE}, PolicyDisposition.ALLOW),
        ("npm install", {LocalEffect.DEPENDENCY_CHANGE, LocalEffect.WORKSPACE_WRITE, LocalEffect.EXTERNAL_NETWORK, LocalEffect.HOST}, PolicyDisposition.REQUIRE_APPROVAL),
        ("npm install -g pkg", {LocalEffect.DEPENDENCY_CHANGE, LocalEffect.WORKSPACE_WRITE, LocalEffect.EXTERNAL_NETWORK, LocalEffect.HOST}, PolicyDisposition.REQUIRE_APPROVAL),
        ("Restart-Service spooler", {LocalEffect.SERVICE}, PolicyDisposition.REQUIRE_APPROVAL),
        ("New-LocalUser demo", {LocalEffect.ACCOUNT}, PolicyDisposition.REQUIRE_APPROVAL),
        ("reg.exe add HKCU\\Software\\Demo", {LocalEffect.REGISTRY}, PolicyDisposition.REQUIRE_APPROVAL),
        ("Invoke-WebRequest https://example.com", {LocalEffect.EXTERNAL_NETWORK}, PolicyDisposition.REQUIRE_APPROVAL),
        ("Start-Process worker.exe", {LocalEffect.PERSISTENT_PROCESS}, PolicyDisposition.REQUIRE_APPROVAL),
        ("Invoke-Expression $payload", {LocalEffect.UNKNOWN}, PolicyDisposition.REQUIRE_APPROVAL),
        ("Unknown-Launcher do-something", {LocalEffect.UNKNOWN}, PolicyDisposition.REQUIRE_APPROVAL),
    ),
)
@pytest.mark.asyncio
async def test_local_effect_security_matrix(tmp_path, command, effects, disposition):
    policy = FleetOpsPolicy(
        "demo",
        environment_kind="test",
        local_deny_matcher=DenyPatternMatcher.empty(),
    )
    request = local_request(command, tmp_path, tmp_path)
    decision = await policy.evaluate(request)
    assert request.local_execution is not None
    assert request.local_execution.analysis.effects == effects
    assert decision.disposition is disposition
    assert decision.reason_code


@pytest.mark.asyncio
async def test_local_policy_allows_workspace_write_and_asks_for_external_or_dynamic_paths(
    tmp_path,
):
    workspace = tmp_path / "workspace"
    external = tmp_path / "external"
    workspace.mkdir()
    external.mkdir()
    policy = local_policy()

    inside = await policy.evaluate(
        local_request("Set-Content x.txt ok", workspace, workspace)
    )
    outside = await policy.evaluate(
        local_request("Set-Content x.txt ok", external, workspace)
    )
    dynamic = await policy.evaluate(
        local_request("Set-Content $env:TEMP\\x.txt ok", workspace, workspace)
    )

    assert inside.disposition is PolicyDisposition.ALLOW
    assert outside.disposition is PolicyDisposition.REQUIRE_APPROVAL
    assert dynamic.disposition is PolicyDisposition.REQUIRE_APPROVAL


@pytest.mark.asyncio
async def test_local_policy_denies_configured_dangerous_command(tmp_path):
    decision = await local_policy().evaluate(
        local_request("Restart-Computer", tmp_path, tmp_path)
    )

    assert decision.disposition is PolicyDisposition.DENY
    assert decision.reason_code == "dangerous_command_blocked"


@pytest.mark.asyncio
async def test_workspace_guard_handles_root_equality_and_relative_escape(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    policy = local_policy()
    root = await policy.evaluate(local_request("Set-Content x.txt ok", workspace, workspace))
    relative = await policy.evaluate(local_request("Set-Content x.txt ok", Path("."), workspace))
    escaped = await policy.evaluate(
        local_request("Set-Content -Path ..\\outside.txt -Value x", workspace, workspace)
    )
    assert root.disposition is PolicyDisposition.ALLOW
    assert relative.disposition is PolicyDisposition.ALLOW
    assert escaped.disposition is PolicyDisposition.REQUIRE_APPROVAL


@pytest.mark.asyncio
async def test_local_dependency_position_argument_cannot_escape_workspace(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    execution = normalize_local_execution(
        action="start",
        command_text=r"pip install -r ..\outside\requirements.txt",
        working_directory=str(workspace),
        shell_dialect="powershell",
        process_id=None,
        workspace_root=str(workspace),
        session_id="session-1",
        source_run_id="run-1",
        source_call_id="call-1",
        retention_scope="run",
        settings=local_settings(),
        parser=PowerShellAstParser(),
        policy_version="test",
        executor_version=WindowsLocalProcessDriver.executor_version,
    )
    decision = await local_policy().evaluate(
        local_request(
            r"pip install -r ..\outside\requirements.txt",
            workspace,
            workspace,
        )
    )

    assert any(
        not item.resolved_path.startswith(str(workspace))
        for item in execution.analysis.path_references
    )
    assert decision.disposition is PolicyDisposition.REQUIRE_APPROVAL


@pytest.mark.asyncio
async def test_local_redirection_target_cannot_escape_workspace(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    request = local_request(
        r"Write-Output pwned > ..\outside.txt",
        workspace,
        workspace,
    )
    decision = await local_policy().evaluate(request)

    assert request.local_execution is not None
    assert any(
        not item.resolved_path.startswith(str(workspace))
        for item in request.local_execution.analysis.path_references
    )
    assert decision.disposition is PolicyDisposition.REQUIRE_APPROVAL


@pytest.mark.parametrize(
    "command",
        (
            "npm install -g pkg --offline",
            "npm install pkg --offline --ignore-scripts --global=true",
            "npm install pkg --offline",
            "pip install pkg --no-index",
            "pip install pkg --no-index --user",
        ),
)
@pytest.mark.asyncio
async def test_dependency_install_that_is_global_or_runs_scripts_requires_approval(
    tmp_path, command
):
    request = local_request(command, tmp_path, tmp_path)
    decision = await local_policy().evaluate(request)

    assert request.local_execution is not None
    assert decision.disposition is PolicyDisposition.REQUIRE_APPROVAL
    assert decision.reason_code in {
        "local_effects_require_approval",
        "local_analysis_incomplete",
    }


@pytest.mark.asyncio
async def test_local_approval_is_call_level_without_step_decisions(tmp_path):
    request = local_request("Set-Content x.txt ok", tmp_path, tmp_path)
    policy_decision = PolicyDecision(
        PolicyDisposition.REQUIRE_APPROVAL,
        "workspace_boundary_requires_approval",
        "approval required",
        ("workspace_boundary",),
    )
    plan = ActionPlanService().create(
        actor_id="operator",
        session_id="session-1",
        session_revision=1,
        environment_id="demo",
        source_run_id="run-1",
        source_call_id="call-1",
        tool_name="local_execute_command",
        target_ids=(),
        validated_arguments={"command_text": "Set-Content x.txt ok"},
        permission=request,
        decision=policy_decision,
    )
    approvals = ApprovalService()

    assert isinstance(plan.subject, LocalCallApprovalSubject)
    assert plan.subject.execution == request.local_execution
    with pytest.raises(ApprovalError) as missing:
        await approvals.decide_step(
            plan,
            step_id="call-1",
            approved=False,
            actor_id="operator",
            action_plan_hash=plan.action_plan_hash,
            session_revision=1,
        )
    assert missing.value.code == "approval_subject_not_step_based"
    approval, authorization = await approvals.approve(
        plan,
        actor_id="operator",
        action_plan_hash=plan.action_plan_hash,
        session_revision=1,
    )
    assert approval.subject == authorization.subject == plan.subject
    assert approval.subject_digest == authorization.subject_digest
    tampered_subject = authorization.subject.model_copy(
        update={"policy_reason_code": "tampered"}
    )
    with pytest.raises(ApprovalError) as tampered:
        await approvals.consume(
            plan,
            approval,
            authorization.model_copy(update={"subject": tampered_subject}),
        )
    assert tampered.value.code == "authorization_invalid"
    await approvals.consume(plan, approval, authorization)


@pytest.mark.asyncio
async def test_local_runtime_auto_runs_workspace_and_gates_external_directory(tmp_path):
    workspace = tmp_path / "workspace"
    external = tmp_path / "external"
    workspace.mkdir()
    external.mkdir()
    settings = local_settings(global_timeout_ms=5_000)
    driver = WindowsLocalProcessDriver(settings=settings)
    executor = LocalExecutionService(driver, settings, MemoryAuditPort())
    registry = ToolRegistry()
    registry.register(LocalExecuteCommandTool(executor))
    registry.freeze()
    inventory = InventoryService(
        YamlInventoryRepository(Path("infra/demo/inventory/demo.yaml")).load()
    )
    policy = FleetOpsPolicy(
        "demo",
        environment_kind="test",
        local_deny_matcher=DenyPatternMatcher.empty(),
    )
    approvals = ApprovalService()
    runtime = ToolRuntime(
        registry,
        policy,
        InventoryTargetResolver(inventory),
        MemoryAuditPort(),
        MemoryEvidencePort(),
        FakeRedactor(),
        environment_id="demo",
        max_concurrent_tools=1,
        permission_requests=FleetOpsPermissionRequestFactory(
            TreeSitterBashParser(),
            policy_version=policy.version,
            local_command_parser=PowerShellAstParser(),
            local_execution_settings=settings,
        ),
        action_plans=ActionPlanService(),
        approvals=approvals,
    )
    context, _ = make_context(
        spec=make_spec(tool_names=("local_execute_command",)),
        run_id="local-runtime",
    )
    context.session_id = "session-1"
    context.session_revision = 1
    context.workspace_root = str(workspace)

    try:
        inside = (
            await runtime.invoke_many(
                (
                    ToolCallIntent(
                        "inside",
                        "local_execute_command",
                        json.dumps({"command_text": "Write-Output inside"}),
                    ),
                ),
                context,
            )
        )[0]
        relative_inside = (
            await runtime.invoke_many(
                (
                    ToolCallIntent(
                        "relative-inside",
                        "local_execute_command",
                        json.dumps(
                            {
                                "command_text": "Write-Output (Get-Location).Path",
                                "working_directory": ".",
                            }
                        ),
                    ),
                ),
                context,
            )
        )[0]
        nonzero = (
            await runtime.invoke_many(
                (
                    ToolCallIntent(
                        "nonzero",
                        "local_execute_command",
                        json.dumps(
                            {"command_text": "Write-Output failure; exit 7"}
                        ),
                    ),
                ),
                context,
            )
        )[0]
        proposal = (
            await runtime.invoke_many(
                (
                    ToolCallIntent(
                        "outside",
                        "local_execute_command",
                        json.dumps(
                            {
                                "command_text": "Write-Output outside",
                                "working_directory": str(external),
                            }
                        ),
                    ),
                ),
                context,
            )
        )[0]

        assert inside.result.status is ToolStatus.SUCCESS
        assert inside.result.data["status"] == "exited"
        assert "inside" in inside.result.data["stdout"]
        assert relative_inside.result.status is ToolStatus.SUCCESS
        assert Path(relative_inside.result.data["stdout"].strip()) == workspace
        assert nonzero.result.status is ToolStatus.FAILED
        assert nonzero.result.error.code == "local_process_exit_nonzero"
        assert proposal.directive is ToolDirective.AWAIT_APPROVAL
        plan = proposal.directive_payload.plan
        assert isinstance(plan.subject, LocalCallApprovalSubject)
        approval, authorization = await runtime.approve_plan(
            plan,
            actor_id=context.actor_id,
            action_plan_hash=plan.action_plan_hash,
            session_revision=plan.session_revision,
        )

        resumed_context, _ = make_context(
            spec=make_spec(tool_names=("local_execute_command",)),
            run_id="local-runtime-resumed",
        )
        resumed_context.session_id = context.session_id
        resumed_context.session_revision = context.session_revision + 1
        resumed_context.workspace_root = context.workspace_root
        completed = await runtime.execute_authorized_plan(
            plan, approval, authorization, resumed_context
        )

        assert completed.result.status is ToolStatus.SUCCESS
        assert completed.result.data["status"] == "exited"
        assert "outside" in completed.result.data["stdout"]
    finally:
        await executor.cleanup_all()
