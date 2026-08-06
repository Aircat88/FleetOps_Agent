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
    StepApprovalStatus,
)
from fleetops.application.services.deny_patterns import DenyPatternMatcher
from fleetops.application.services.inventory_service import (
    InventoryService,
    InventoryTargetResolver,
)
from fleetops.application.services.permission_service import (
    FleetOpsPermissionRequestFactory,
    FleetOpsPolicy,
)
from fleetops.application.services.workspace_guard import evaluate_local_permission
from fleetops.config.policy import load_deny_patterns
from fleetops.infrastructure.inventory.yaml_repository import YamlInventoryRepository
from fleetops.infrastructure.local.process_executor import LocalProcessExecutor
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


def local_request(command: str, cwd: Path, workspace: Path, *, action=None, pid=None):
    value = LocalExecuteInput(
        command_text=command,
        working_directory=str(cwd),
        action=action,
        pid=pid,
    )
    return FleetOpsPermissionRequestFactory(
        TreeSitterBashParser(), policy_version="test"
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
    )


def local_policy() -> FleetOpsPolicy:
    config = load_deny_patterns(Path("config/policies/deny_patterns.yaml"))
    return FleetOpsPolicy(
        "demo",
        environment_kind="test",
        local_deny_matcher=DenyPatternMatcher.from_config(config, target="local"),
    )


@pytest.mark.asyncio
async def test_local_policy_allows_workspace_and_asks_for_external_or_dynamic_paths(
    tmp_path,
):
    workspace = tmp_path / "workspace"
    external = tmp_path / "external"
    workspace.mkdir()
    external.mkdir()
    policy = local_policy()

    inside = await policy.evaluate(local_request("npm install", workspace, workspace))
    outside = await policy.evaluate(local_request("npm install", external, workspace))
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


def test_workspace_guard_handles_root_equality_and_relative_escape(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    assert evaluate_local_permission("npm install", str(workspace), str(workspace)) == "allow"
    assert evaluate_local_permission("npm install", ".", str(workspace)) == "allow"
    assert (
        evaluate_local_permission(
            "Set-Content -Path ..\\outside.txt -Value x",
            str(workspace),
            str(workspace),
        )
        == "require_approval"
    )


@pytest.mark.asyncio
async def test_step_approval_requires_every_decision_and_preserves_rejections(tmp_path):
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

    with pytest.raises(ApprovalError) as pending:
        await approvals.approve(
            plan,
            actor_id="operator",
            action_plan_hash=plan.action_plan_hash,
            session_revision=1,
        )
    assert pending.value.code == "approval_steps_pending"

    steps = await approvals.decide_step(
        plan,
        step_id="call-1",
        approved=False,
        actor_id="operator",
        action_plan_hash=plan.action_plan_hash,
        session_revision=1,
    )
    assert steps[0].approval is StepApprovalStatus.USER_REJECTED
    with pytest.raises(ApprovalError) as empty:
        await approvals.approve(
            plan,
            actor_id="operator",
            action_plan_hash=plan.action_plan_hash,
            session_revision=1,
        )
    assert empty.value.code == "approval_no_steps_selected"


@pytest.mark.asyncio
async def test_local_runtime_auto_runs_workspace_and_gates_external_directory(tmp_path):
    workspace = tmp_path / "workspace"
    external = tmp_path / "external"
    workspace.mkdir()
    external.mkdir()
    executor = LocalProcessExecutor(global_timeout_ms=5_000)
    registry = ToolRegistry()
    registry.register(LocalExecuteCommandTool(executor, DenyPatternMatcher.empty()))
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
            TreeSitterBashParser(), policy_version=policy.version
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
                                "command_text": "(Get-Location).Path",
                                "working_directory": ".",
                            }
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
        assert inside.result.data["status"] == "completed"
        assert "inside" in inside.result.data["stdout"]
        assert relative_inside.result.status is ToolStatus.SUCCESS
        assert Path(relative_inside.result.data["stdout"].strip()) == workspace
        assert proposal.directive is ToolDirective.AWAIT_APPROVAL
        plan = proposal.directive_payload.plan
        await runtime.decide_plan_step(
            plan,
            step_id="outside",
            approved=True,
            actor_id=context.actor_id,
            action_plan_hash=plan.action_plan_hash,
            session_revision=plan.session_revision,
        )
        approval, authorization = await runtime.approve_plan(
            plan,
            actor_id=context.actor_id,
            action_plan_hash=plan.action_plan_hash,
            session_revision=plan.session_revision,
        )

        completed = await runtime.execute_authorized_plan(
            plan, approval, authorization, context
        )

        assert completed.result.status is ToolStatus.SUCCESS
        assert completed.result.data["status"] == "completed"
        assert "outside" in completed.result.data["stdout"]
    finally:
        await executor.cleanup_orphans()
