from __future__ import annotations

from pathlib import Path
import json

import pytest
from pydantic import ValidationError

from fleetops.application.ports.policy import PlanStage, PolicyDisposition
from fleetops.application.services.inventory_service import InventoryService
from fleetops.application.services.permission_service import (
    CapabilityAnalysisError,
    FleetOpsPermissionRequestFactory,
    FleetOpsPolicy,
)
from fleetops.config.policy import load_policy_config
from fleetops.infrastructure.inventory.yaml_repository import YamlInventoryRepository
from fleetops.infrastructure.shell.tree_sitter_bash import TreeSitterBashParser
from fleetops.tools.builtin.linux_execute_controlled_commands import (
    ExecuteControlledCommandsInput,
    ExecuteControlledCommandsTool,
)
from fleetops.application.services.controlled_execution_service import ControlledExecutionService
from fleetops.application.ports.remote_access import (
    ControlledShellResult,
    DispatchStatus,
    EffectStatus,
    RemoteCommandResult,
)
from fleetops.agent_runtime.budgets import BudgetLimits, BudgetTracker
from fleetops.agent_runtime.run_context import RunContext, RunSpec
from fleetops.testing.fake_event_sink import MemoryEventSink
from fleetops.testing.fake_ports import FakeRedactor, MemoryAuditPort, MemoryEvidencePort
from fleetops.testing.fake_ports import StaticPolicy
from fleetops.agents.fleetops.context import FleetOpsContextAssembler
from fleetops.config.context import ContextSettings
from fleetops.tools.core.registry import ToolRegistry
from fleetops.tools.core.runtime import ToolRuntime
from fleetops.tools.core.types import ToolCallIntent, ToolDirective, ToolStatus
from fleetops.application.services.action_plan_service import ActionPlanService, ApprovalService
from fleetops.application.services.inventory_service import InventoryTargetResolver


def plan_payload() -> dict:
    def batch(batch_id: str, target_id: str) -> dict:
        return {
            "batch_id": batch_id,
            "target_ids": [target_id],
            "write_steps": [
                {
                    "step_id": f"write-{target_id}",
                    "target_id": target_id,
                    "command_text": "/usr/bin/supervisorctl -c /run/fleetops/supervisord.conf restart order-service",
                    "timeout_seconds": 10,
                    "purpose": "restart the discovered service manager entry",
                    "expected_effect": "order-service receives a lifecycle restart",
                }
            ],
            "verification_steps": [
                {
                    "step_id": f"verify-{target_id}",
                    "target_id": target_id,
                    "argv": ["pgrep", "-f", "/opt/fleetops-demo/app.py"],
                    "timeout_seconds": 5,
                    "purpose": "verify the application process",
                    "assertion": {"expected_exit_status": 0},
                }
            ],
        }

    return {
        "goal": "restore order-service",
        "summary": "restart both unhealthy instances after a canary",
        "service_id": "order-service",
        "target_ids": ["app-01", "app-02"],
        "expected_impact": "each instance is briefly unavailable",
        "batches": [batch("canary", "app-01"), batch("remaining", "app-02")],
    }


def inventory() -> InventoryService:
    return InventoryService(
        YamlInventoryRepository(Path("infra/demo/inventory/demo.yaml")).load()
    )


async def validation_outcome(arguments_json: str):
    source = inventory()
    tool = ExecuteControlledCommandsTool(
        ControlledExecutionService(  # type: ignore[arg-type]
            object(), MemoryAuditPort(), "/home/fleetops"
        )
    )
    registry = ToolRegistry()
    registry.register(tool)
    registry.freeze()
    policy = StaticPolicy()
    runtime = ToolRuntime(
        registry,
        policy,
        InventoryTargetResolver(source),
        MemoryAuditPort(),
        MemoryEvidencePort(),
        FakeRedactor(),
        environment_id="demo",
        max_concurrent_tools=1,
        permission_requests=FleetOpsPermissionRequestFactory(
            TreeSitterBashParser(), policy_version=policy.version, inventory=source
        ),
        action_plans=ActionPlanService(),
        approvals=ApprovalService(),
    )
    context = RunContext.create(
        actor_id="fleetops-console",
        spec=RunSpec(
            agent_id="fleetops",
            agent_version="test",
            workflow_id="test",
            workflow_version="test",
            environment_id="demo",
            model_id="fake",
            tool_names=(tool.name,),
            prompt_version="test",
            policy_version=policy.version,
        ),
        budget=BudgetTracker(BudgetLimits()),
        event_sink=MemoryEventSink(),
    )
    return (
        await runtime.invoke_many(
            (ToolCallIntent("invalid", tool.name, arguments_json),), context
        )
    )[0]


def test_schema_freezes_complete_canary_plan_and_rejects_model_supplied_cwd():
    value = ExecuteControlledCommandsInput.model_validate(plan_payload())
    assert value.batches[0].target_ids == ("app-01",)

    invalid = plan_payload()
    invalid["batches"][0]["write_steps"][0]["working_directory"] = "/"
    with pytest.raises(ValidationError):
        ExecuteControlledCommandsInput.model_validate(invalid)

    missing_verification = plan_payload()
    missing_verification["batches"][0]["verification_steps"] = []
    with pytest.raises(ValidationError):
        ExecuteControlledCommandsInput.model_validate(missing_verification)


@pytest.mark.asyncio
async def test_runtime_projects_safe_stable_plan_validation_issue():
    payload = plan_payload()
    payload["batches"][1]["verification_steps"][0]["step_id"] = "write-app-01"
    outcome = await validation_outcome(json.dumps(payload))

    assert outcome.result.error.code == "invalid_arguments"
    assert outcome.result.error.retryable is True
    assert [issue.code for issue in outcome.result.error.issues] == [
        "plan_step_id_not_unique"
    ]
    model_context, _ = FleetOpsContextAssembler(ContextSettings()).project_tool_outcome(
        outcome
    )
    projected = json.loads(model_context)
    assert projected["error"]["issues"][0]["correction"]
    assert "supervisorctl" not in model_context
    assert "errors.pydantic.dev" not in model_context


@pytest.mark.asyncio
async def test_json_field_and_issue_limits_have_distinct_codes():
    malformed = await validation_outcome("{")
    missing = await validation_outcome("{}")
    extra_payload = plan_payload()
    extra_payload["unexpected"] = "secret command text"
    extra = await validation_outcome(json.dumps(extra_payload))

    assert malformed.result.error.code == "invalid_json"
    assert malformed.result.error.issues[0].code == "invalid_json"
    assert missing.result.error.code == "invalid_arguments"
    assert len(missing.result.error.issues) == 5
    assert {issue.code for issue in missing.result.error.issues} == {"missing_field"}
    assert extra.result.error.issues[0].code == "extra_field_not_allowed"
    assert extra.result.error.issues[0].path == ("*",)
    assert "secret command text" not in extra.result.error.issues[0].message


def test_tool_contract_exposes_plan_invariants_in_description_and_schema():
    tool = ExecuteControlledCommandsTool(
        ControlledExecutionService(  # type: ignore[arg-type]
            object(), MemoryAuditPort(), "/home/fleetops"
        )
    )
    spec = tool.get_llm_spec()

    assert "globally unique" in spec.description
    assert "x-fleetops-invariants" in spec.input_schema
    assert any(
        "step_id" in invariant
        for invariant in spec.input_schema["x-fleetops-invariants"]
    )
    write_step_schema = spec.input_schema["$defs"]["ControlledWriteStep"]
    assert "working_directory" not in write_step_schema["properties"]


@pytest.mark.asyncio
async def test_controlled_plan_enters_normalized_permission_and_demo_policy():
    source = inventory()
    config = load_policy_config(Path("config/policies/demo.yaml"))
    policy = FleetOpsPolicy(
        source.environment_id,
        environment_kind=source.environment_kind,
        version=config.version,
        rules=config.command_rules(),
    )
    tool = ExecuteControlledCommandsTool(
        ControlledExecutionService(  # type: ignore[arg-type]
            object(), MemoryAuditPort(), "/home/fleetops"
        )
    )
    value = ExecuteControlledCommandsInput.model_validate(plan_payload())
    request = FleetOpsPermissionRequestFactory(
        TreeSitterBashParser(), policy_version=policy.version, inventory=source
    ).build(
        actor_id="fleetops-console",
        environment_id="demo",
        protocol=tool.get_definition().protocol,
        target_ids=value.target_ids,
        validated_input=value,
        read_only=False,
        risk="high",
        timeout_seconds=110,
        concurrency_safe=False,
        tool_name=tool.name,
        tool_schema_hash=tool.get_definition().schema_hash,
    )
    decision = await policy.evaluate(request)

    assert request.service_ids == ("order-service",)
    assert {clause.stage for clause in request.clauses} == {
        PlanStage.WRITE,
        PlanStage.VERIFICATION,
    }
    assert {
        clause.working_directory
        for clause in request.clauses
        if clause.stage is PlanStage.WRITE
    } == {"/home/fleetops"}
    assert request.inventory_snapshot_id == source.snapshot_id
    assert max(clause.timeout_seconds for clause in request.clauses) == 10
    assert decision.disposition is PolicyDisposition.REQUIRE_APPROVAL

    production = FleetOpsPolicy(
        source.environment_id,
        environment_kind="production",
        version=config.version,
        rules=config.command_rules(),
    )
    assert (await production.evaluate(request)).reason_code == "production_write_denied"


@pytest.mark.asyncio
async def test_unlisted_sudo_command_is_denied_by_declarative_policy():
    source = inventory()
    config = load_policy_config(Path("config/policies/demo.yaml"))
    policy = FleetOpsPolicy(
        source.environment_id,
        environment_kind=source.environment_kind,
        version=config.version,
        rules=config.command_rules(),
    )
    payload = plan_payload()
    payload.update(service_id="gateway-service", target_ids=["gateway-01"])
    payload["batches"] = [
        {
            "batch_id": "canary",
            "target_ids": ["gateway-01"],
            "write_steps": [
                {
                    "step_id": "write-gateway",
                    "target_id": "gateway-01",
                    "command_text": "sudo -n /usr/bin/id",
                    "timeout_seconds": 10,
                    "purpose": "attempt an unlisted sudo command",
                    "expected_effect": "none",
                }
            ],
            "verification_steps": [
                {
                    "step_id": "verify-gateway",
                    "target_id": "gateway-01",
                    "argv": ["pgrep", "-x", "nginx"],
                    "timeout_seconds": 5,
                    "purpose": "verify nginx",
                    "assertion": {"expected_exit_status": 0},
                }
            ],
        }
    ]
    value = ExecuteControlledCommandsInput.model_validate(payload)
    request = FleetOpsPermissionRequestFactory(
        TreeSitterBashParser(), policy_version=policy.version, inventory=source
    ).build(
        actor_id="fleetops-console",
        environment_id="demo",
        protocol=ExecuteControlledCommandsTool(
            ControlledExecutionService(  # type: ignore[arg-type]
                object(), MemoryAuditPort(), "/home/fleetops"
            )
        ).get_definition().protocol,
        target_ids=value.target_ids,
        validated_input=value,
        read_only=False,
        risk="high",
        timeout_seconds=110,
        concurrency_safe=False,
        tool_name="linux_execute_controlled_commands",
        tool_schema_hash="0" * 64,
    )
    decision = await policy.evaluate(request)
    assert decision.disposition is PolicyDisposition.DENY
    assert decision.stage is PlanStage.WRITE
    assert decision.step_id == "write-gateway"
    assert decision.target_id == "gateway-01"


def test_mutating_verification_is_rejected_with_stage_specific_code():
    source = inventory()
    payload = plan_payload()
    payload["batches"][0]["verification_steps"][0]["argv"] = [
        "rm",
        "/tmp/service",
    ]
    value = ExecuteControlledCommandsInput.model_validate(payload)
    tool = ExecuteControlledCommandsTool(
        ControlledExecutionService(  # type: ignore[arg-type]
            object(), MemoryAuditPort(), "/home/fleetops"
        )
    )

    with pytest.raises(CapabilityAnalysisError) as caught:
        FleetOpsPermissionRequestFactory(
            TreeSitterBashParser(), policy_version="policy-v1", inventory=source
        ).build(
            actor_id="fleetops-console",
            environment_id="demo",
            protocol=tool.get_definition().protocol,
            target_ids=value.target_ids,
            validated_input=value,
            read_only=False,
            risk="high",
            timeout_seconds=110,
            concurrency_safe=False,
            tool_name=tool.name,
            tool_schema_hash=tool.get_definition().schema_hash,
        )

    assert caught.value.code == "verification_command_not_allowed"


@pytest.mark.asyncio
async def test_non_inventory_service_target_is_rejected_by_governance():
    source = inventory()
    value = ExecuteControlledCommandsInput.model_validate(plan_payload()).model_copy(
        update={"service_id": "gateway-service"}
    )
    factory = FleetOpsPermissionRequestFactory(
        TreeSitterBashParser(), policy_version="test", inventory=source
    )
    with pytest.raises(ValueError) as caught:
        factory.build(
            actor_id="fleetops-console",
            environment_id="demo",
            protocol=ExecuteControlledCommandsTool(
                ControlledExecutionService(  # type: ignore[arg-type]
                    object(), MemoryAuditPort(), "/home/fleetops"
                )
            ).get_definition().protocol,
            target_ids=value.target_ids,
            validated_input=value,
            read_only=False,
            risk="high",
            timeout_seconds=110,
            concurrency_safe=False,
            tool_name="linux_execute_controlled_commands",
            tool_schema_hash="0" * 64,
        )
    assert getattr(caught.value, "code", None) == "service_target_mismatch"


class RuntimeRemote:
    def __init__(self) -> None:
        self.write_calls = 0

    async def run_shell(self, host_id, command, *, timeout_seconds):
        del timeout_seconds
        self.write_calls += 1
        return ControlledShellResult(
            host_id,
            command.command_id,
            DispatchStatus.ACKNOWLEDGED,
            EffectStatus.SUCCEEDED,
            0,
            "secret-token changed",
            "",
            1,
        )

    async def run(self, host_id, command, *, timeout_seconds=None):
        del timeout_seconds
        return RemoteCommandResult(host_id, command.command_id, 0, "healthy", "", 1)


@pytest.mark.asyncio
async def test_runtime_freezes_then_executes_same_plan_with_full_correlation_and_redaction():
    source = inventory()
    config = load_policy_config(Path("config/policies/demo.yaml"))
    policy = FleetOpsPolicy(
        source.environment_id,
        environment_kind=source.environment_kind,
        version=config.version,
        rules=config.command_rules(),
    )
    remote = RuntimeRemote()
    audit = MemoryAuditPort()
    evidence = MemoryEvidencePort()
    tool = ExecuteControlledCommandsTool(
        ControlledExecutionService(remote, audit, "/home/fleetops")
    )
    registry = ToolRegistry()
    registry.register(tool)
    registry.freeze()
    runtime = ToolRuntime(
        registry,
        policy,
        InventoryTargetResolver(source),
        audit,
        evidence,
        FakeRedactor(("secret-token",)),
        environment_id="demo",
        max_concurrent_tools=1,
        permission_requests=FleetOpsPermissionRequestFactory(
            TreeSitterBashParser(), policy_version=policy.version, inventory=source
        ),
        action_plans=ActionPlanService(),
        approvals=ApprovalService(),
    )
    spec = RunSpec(
        agent_id="fleetops",
        agent_version="test",
        workflow_id="test",
        workflow_version="test",
        environment_id="demo",
        model_id="fake",
        tool_names=(tool.name,),
        prompt_version="test",
        policy_version=policy.version,
    )

    def run(revision: int) -> RunContext:
        return RunContext.create(
            actor_id="fleetops-console",
            spec=spec,
            budget=BudgetTracker(BudgetLimits()),
            event_sink=MemoryEventSink(),
            session_id="session-1",
            session_revision=revision,
        )

    proposal = (
        await runtime.invoke_many(
            (
                ToolCallIntent(
                    "write-1", tool.name, json.dumps(plan_payload(), ensure_ascii=False)
                ),
            ),
            run(1),
        )
    )[0]
    assert proposal.directive is ToolDirective.AWAIT_APPROVAL
    assert remote.write_calls == 0
    plan = proposal.directive_payload.plan
    assert plan.inventory_snapshot_id == source.snapshot_id
    assert plan.policy_rule_ids == ("demo_order_supervisor_requires_approval",)
    assert {
        (item["stage"], item["batch_id"], item["step_id"], item["target_id"])
        for item in plan.permission_snapshot["clauses"]
    } == {
        ("write", "canary", "write-app-01", "app-01"),
        ("verification", "canary", "verify-app-01", "app-01"),
        ("write", "remaining", "write-app-02", "app-02"),
        ("verification", "remaining", "verify-app-02", "app-02"),
    }
    for step in plan.step_approvals:
        await runtime.decide_plan_step(
            plan,
            step_id=step.step_id,
            approved=True,
            actor_id="fleetops-console",
            action_plan_hash=plan.action_plan_hash,
            session_revision=1,
        )
    approval, authorization = await runtime.approve_plan(
        plan,
        actor_id="fleetops-console",
        action_plan_hash=plan.action_plan_hash,
        session_revision=1,
    )

    completed = await runtime.execute_authorized_plan(
        plan, approval, authorization, run(2)
    )

    assert completed.result.status is ToolStatus.SUCCESS
    assert remote.write_calls == 2
    assert evidence.entries
    assert "secret-token" not in evidence.entries[0]["raw_output"]
    completed_audits = [record for record in audit.records if record.event == "completed"]
    assert completed_audits[-1].plan_id == plan.plan_id
    assert completed_audits[-1].authorization_id == authorization.authorization_id
