from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from pydantic import BaseModel

from fleetops.agent_runtime.budgets import BudgetLimits, BudgetTracker
from fleetops.agent_runtime.run_context import RunContext, RunSpec
from fleetops.application.ports.policy import (
    CapabilityProtocol,
    PlanStage,
    PolicyDecision,
    PolicyDisposition,
)
from fleetops.application.services.action_plan_service import (
    ActionPlanService,
    ApprovalError,
    ApprovalService,
    RemoteActionPlanSubject,
    StepApprovalStatus,
)
from fleetops.application.services.inventory_service import InventoryService, InventoryTargetResolver
from fleetops.application.services.permission_service import FleetOpsPermissionRequestFactory
from fleetops.infrastructure.inventory.yaml_repository import YamlInventoryRepository
from fleetops.infrastructure.shell.tree_sitter_bash import TreeSitterBashParser
from fleetops.testing.fake_event_sink import MemoryEventSink
from fleetops.testing.fake_ports import (
    FakeRedactor,
    MemoryArtifactStore,
    MemoryAuditPort,
    StaticPolicy,
)
from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.registry import ToolRegistry
from fleetops.tools.core.runtime import ToolRuntime
from fleetops.tools.core.types import (
    ToolCallIntent,
    ToolConvergenceGroup,
    ToolDefinition,
    ToolDirective,
    ToolExecutionContext,
    ToolHandlerOutcome,
    ToolHandlerOutput,
    ToolEffectKind,
    ToolProgressKind,
    ToolRisk,
    ToolStatus,
    ToolTargetKind,
)
from fleetops.tools.builtin.linux_execute_controlled_commands import (
    ExecuteControlledCommandsInput,
)


class ControlledOutput(BaseModel):
    changed: bool


class RecordingWriteTool(FleetOpsTool):
    name = "linux_controlled_test"
    description = "Test-only generic controlled Shell capability"
    input_model = ExecuteControlledCommandsInput
    output_model = ControlledOutput

    def __init__(self) -> None:
        self.calls = 0
        self.requests = []

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name,
            description=self.description,
            input_model=self.input_model,
            output_model=self.output_model,
            read_only=False,
            concurrency_safe=False,
            exclusive=True,
            idempotent=False,
            risk=ToolRisk.HIGH,
            timeout_seconds=5,
            effect_kind=ToolEffectKind.WRITE,
            progress_kind=ToolProgressKind.CONTROLLED_EXECUTION,
            convergence_group=ToolConvergenceGroup.CONTROLLED_EXECUTION,
            protocol=CapabilityProtocol.CONTROLLED_SHELL,
            target_kind=ToolTargetKind.HOST_SET,
            allowed_directives=frozenset(
                {ToolDirective.CONTINUE_REASONING, ToolDirective.AWAIT_APPROVAL}
            ),
        )

    async def execute(self, request: BaseModel, context: ToolExecutionContext):
        del context
        self.calls += 1
        self.requests.append(request)
        return ToolHandlerOutcome(
            ToolHandlerOutput(
                {"changed": True},
                "Controlled change completed",
                status=ToolStatus.SUCCESS,
            ),
            ToolDirective.CONTINUE_REASONING,
        )


def setup_runtime(*, audit=None, decision: PolicyDecision | None = None):
    inventory = InventoryService(
        YamlInventoryRepository(Path("infra/demo/inventory/demo.yaml")).load()
    )
    tool = RecordingWriteTool()
    registry = ToolRegistry()
    registry.register(tool)
    registry.freeze()
    policy = StaticPolicy(
        decision or PolicyDecision(
            PolicyDisposition.REQUIRE_APPROVAL,
            "write_requires_approval",
            "Exact plan requires approval",
            ("write_requires_approval",),
        )
    )
    approvals = ApprovalService()
    runtime = ToolRuntime(
        registry,
        policy,
        InventoryTargetResolver(inventory),
        audit or MemoryAuditPort(),
        MemoryArtifactStore(),
        FakeRedactor(),
        environment_id="demo",
        max_concurrent_tools=2,
        permission_requests=FleetOpsPermissionRequestFactory(
            TreeSitterBashParser(), policy_version=policy.version, inventory=inventory
        ),
        action_plans=ActionPlanService(),
        approvals=approvals,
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
    context = RunContext.create(
        actor_id="operator",
        spec=spec,
        budget=BudgetTracker(BudgetLimits()),
        event_sink=MemoryEventSink(),
        session_id="session-1",
        session_revision=3,
    )
    arguments = json.dumps(
        {
            "goal": "restore service",
            "summary": "restart one canary",
            "service_id": "order-service",
            "target_ids": ["app-01"],
            "expected_impact": "brief interruption",
            "batches": [
                {
                    "batch_id": "canary",
                    "target_ids": ["app-01"],
                    "write_steps": [
                        {
                            "step_id": "change-app-01",
                            "target_id": "app-01",
                            "command": {
                                "executable": "/usr/bin/supervisorctl",
                                "argv": [
                                    "-c",
                                    "/run/fleetops/supervisord.conf",
                                    "restart",
                                    "order-service",
                                ],
                                "elevation": "none",
                            },
                            "timeout_seconds": 10,
                            "purpose": "restart the unhealthy service",
                            "expected_effect": "service restarts",
                        }
                    ],
                    "verification_steps": [
                        {
                            "kind": "command",
                            "step_id": "verify-app-01",
                            "target_id": "app-01",
                            "argv": ["pgrep", "-f", "/opt/fleetops-demo/app.py"],
                            "timeout_seconds": 5,
                            "purpose": "verify service process",
                            "assertion": {"expected_exit_status": 0},
                        }
                    ],
                }
            ],
        }
    )
    return runtime, tool, context, ToolCallIntent("write-1", tool.name, arguments)


async def approve_all_steps(runtime, plan, actor_id="operator"):
    assert isinstance(plan.subject, RemoteActionPlanSubject)
    for step in plan.subject.step_approvals:
        await runtime.decide_plan_step(
            plan,
            step_id=step.step_id,
            approved=True,
            actor_id=actor_id,
            action_plan_hash=plan.action_plan_hash,
            session_revision=plan.session_revision,
        )


@pytest.mark.asyncio
async def test_policy_denial_exposes_only_safe_step_location():
    decision = PolicyDecision(
        PolicyDisposition.DENY,
        "write_command_not_allowed",
        "Write command is not allowed",
        stage=PlanStage.WRITE,
        batch_id="canary",
        step_id="change-app-01",
        target_id="app-01",
    )
    runtime, tool, context, intent = setup_runtime(decision=decision)

    outcome = (await runtime.invoke_many((intent,), context))[0]

    assert outcome.result.status is ToolStatus.DENIED
    assert outcome.result.error.stage == "write"
    assert outcome.result.error.batch_id == "canary"
    assert outcome.result.error.step_id == "change-app-01"
    assert outcome.result.error.target_id == "app-01"
    assert tool.calls == 0


@pytest.mark.asyncio
async def test_unapproved_proposal_never_calls_handler_and_authorization_is_single_use():
    runtime, tool, context, intent = setup_runtime()
    proposal = (await runtime.invoke_many((intent,), context))[0]

    assert proposal.directive is ToolDirective.AWAIT_APPROVAL
    assert proposal.result.status is ToolStatus.SUCCESS
    assert tool.calls == 0
    request = proposal.directive_payload
    plan = request.plan
    assert isinstance(plan.subject, RemoteActionPlanSubject)
    assert request.subject == plan.subject
    await approve_all_steps(runtime, plan)
    approval, authorization = await runtime.approve_plan(
        plan,
        actor_id="operator",
        action_plan_hash=plan.action_plan_hash,
        session_revision=plan.session_revision,
    )
    assert isinstance(approval.subject, RemoteActionPlanSubject)
    assert approval.subject == authorization.subject
    assert approval.subject_digest == authorization.subject_digest
    assert all(
        step.approval is StepApprovalStatus.USER_APPROVED
        for step in approval.subject.step_approvals
    )

    completed = await runtime.execute_authorized_plan(
        plan, approval, authorization, context
    )
    replay = await runtime.execute_authorized_plan(
        plan, approval, authorization, context
    )

    assert completed.result.status is ToolStatus.SUCCESS
    assert replay.result.status is ToolStatus.DENIED
    assert replay.result.error.code == "authorization_consumed"
    assert tool.calls == 1


@pytest.mark.asyncio
async def test_tampering_and_concurrent_approval_fail_closed():
    runtime, tool, context, intent = setup_runtime()
    proposal = (await runtime.invoke_many((intent,), context))[0]
    plan = proposal.directive_payload.plan
    tampered = plan.model_copy(
        update={"validated_arguments": {**plan.validated_arguments, "target_ids": ["app-02"]}}
    )
    with pytest.raises(ApprovalError) as caught:
        await runtime.approve_plan(
            tampered,
            actor_id="operator",
            action_plan_hash=plan.action_plan_hash,
            session_revision=plan.session_revision,
        )
    assert caught.value.code == "action_plan_tampered"

    tampered_arguments = json.loads(json.dumps(plan.validated_arguments))
    tampered_arguments["batches"][0]["write_steps"][0]["command"][
        "executable"
    ] = "/usr/bin/false"
    tampered_command = plan.model_copy(
        update={"validated_arguments": tampered_arguments}
    )
    with pytest.raises(ApprovalError) as caught:
        await runtime.approve_plan(
            tampered_command,
            actor_id="operator",
            action_plan_hash=plan.action_plan_hash,
            session_revision=plan.session_revision,
        )
    assert caught.value.code == "action_plan_tampered"

    pending_results = await asyncio.gather(
        *(
            runtime.approve_plan(
                plan,
                actor_id="operator",
                action_plan_hash=plan.action_plan_hash,
                session_revision=plan.session_revision,
            )
            for _ in range(2)
        ),
        return_exceptions=True,
    )
    assert all(
        getattr(item, "code", None) == "approval_steps_pending"
        for item in pending_results
    )
    await approve_all_steps(runtime, plan)
    results = await asyncio.gather(
        *(
            runtime.approve_plan(
                plan,
                actor_id="operator",
                action_plan_hash=plan.action_plan_hash,
                session_revision=plan.session_revision,
            )
            for _ in range(2)
        ),
        return_exceptions=True,
    )
    assert sum(not isinstance(item, Exception) for item in results) == 1
    assert tool.calls == 0


@pytest.mark.asyncio
async def test_authorization_is_burned_when_write_before_audit_fails():
    audit = MemoryAuditPort(fail_on_event="authorized")
    runtime, tool, context, intent = setup_runtime(audit=audit)
    proposal = (await runtime.invoke_many((intent,), context))[0]
    plan = proposal.directive_payload.plan
    await approve_all_steps(runtime, plan)
    approval, authorization = await runtime.approve_plan(
        plan,
        actor_id="operator",
        action_plan_hash=plan.action_plan_hash,
        session_revision=plan.session_revision,
    )

    failed = await runtime.execute_authorized_plan(plan, approval, authorization, context)
    replay = await runtime.execute_authorized_plan(plan, approval, authorization, context)

    assert failed.result.error.code == "audit_authorized_failed"
    assert replay.result.error.code == "authorization_consumed"
    assert tool.calls == 0


@pytest.mark.asyncio
async def test_rejected_step_is_filtered_and_approved_step_executes_as_partial():
    runtime, tool, context, _ = setup_runtime()
    arguments = {
        "goal": "restore service",
        "summary": "restart canary and rollout",
        "service_id": "order-service",
        "target_ids": ["app-01", "app-02"],
        "expected_impact": "brief interruption",
        "batches": [
            {
                "batch_id": "canary",
                "target_ids": ["app-01"],
                "write_steps": [
                    {
                        "step_id": "change-app-01",
                        "target_id": "app-01",
                        "command": {
                            "executable": "/usr/bin/supervisorctl",
                            "argv": [
                                "-c",
                                "/run/fleetops/supervisord.conf",
                                "restart",
                                "order-service",
                            ],
                            "elevation": "none",
                        },
                        "timeout_seconds": 10,
                        "purpose": "restart canary",
                        "expected_effect": "service restarts",
                    }
                ],
                "verification_steps": [
                    {
                        "kind": "command",
                        "step_id": "verify-app-01",
                        "target_id": "app-01",
                        "argv": ["pgrep", "-f", "/opt/fleetops-demo/app.py"],
                        "timeout_seconds": 5,
                        "purpose": "verify canary",
                        "assertion": {"expected_exit_status": 0},
                    }
                ],
            },
            {
                "batch_id": "rollout",
                "target_ids": ["app-02"],
                "write_steps": [
                    {
                        "step_id": "change-app-02",
                        "target_id": "app-02",
                        "command": {
                            "executable": "/usr/bin/supervisorctl",
                            "argv": [
                                "-c",
                                "/run/fleetops/supervisord.conf",
                                "restart",
                                "order-service",
                            ],
                            "elevation": "none",
                        },
                        "timeout_seconds": 10,
                        "purpose": "restart rollout",
                        "expected_effect": "service restarts",
                    }
                ],
                "verification_steps": [
                    {
                        "kind": "command",
                        "step_id": "verify-app-02",
                        "target_id": "app-02",
                        "argv": ["pgrep", "-f", "/opt/fleetops-demo/app.py"],
                        "timeout_seconds": 5,
                        "purpose": "verify rollout",
                        "assertion": {"expected_exit_status": 0},
                    }
                ],
            },
        ],
    }
    intent = ToolCallIntent("write-2", tool.name, json.dumps(arguments))
    proposal = (await runtime.invoke_many((intent,), context))[0]
    plan = proposal.directive_payload.plan
    await runtime.decide_plan_step(
        plan,
        step_id="change-app-01",
        approved=True,
        actor_id="operator",
        action_plan_hash=plan.action_plan_hash,
        session_revision=plan.session_revision,
    )
    await runtime.decide_plan_step(
        plan,
        step_id="change-app-02",
        approved=False,
        actor_id="operator",
        action_plan_hash=plan.action_plan_hash,
        session_revision=plan.session_revision,
    )
    approval, authorization = await runtime.approve_plan(
        plan,
        actor_id="operator",
        action_plan_hash=plan.action_plan_hash,
        session_revision=plan.session_revision,
    )

    outcome = await runtime.execute_authorized_plan(
        plan, approval, authorization, context
    )

    assert outcome.result.status is ToolStatus.PARTIAL
    assert tool.calls == 1
    executed = tool.requests[0]
    assert executed.target_ids == ("app-01",)
    assert [batch.batch_id for batch in executed.batches] == ["canary"]
    assert executed.batches[0].write_steps[0].step_id == "change-app-01"


@pytest.mark.asyncio
async def test_rejected_write_also_filters_its_step_result_verification():
    runtime, tool, context, _ = setup_runtime()
    payload = {
        "goal": "restore service",
        "summary": "run two controlled service actions",
        "service_id": "order-service",
        "target_ids": ["app-01"],
        "expected_impact": "brief interruption",
        "batches": [
            {
                "batch_id": "canary",
                "target_ids": ["app-01"],
                "write_steps": [
                    {
                        "step_id": f"change-{verb}",
                        "target_id": "app-01",
                        "command": {
                            "executable": "/usr/bin/supervisorctl",
                            "argv": [
                                "-c",
                                "/run/fleetops/supervisord.conf",
                                verb,
                                "order-service",
                            ],
                            "elevation": "none",
                        },
                        "timeout_seconds": 10,
                        "purpose": f"{verb} the service",
                        "expected_effect": f"service receives {verb}",
                    }
                    for verb in ("start", "restart")
                ],
                "verification_steps": [
                    {
                        "kind": "step_result",
                        "step_id": f"verify-{verb}",
                        "target_id": "app-01",
                        "source_step_id": f"change-{verb}",
                        "purpose": f"verify {verb} result",
                        "assertion": {"expected_exit_status": 0},
                    }
                    for verb in ("start", "restart")
                ],
            }
        ],
    }
    proposal = (
        await runtime.invoke_many(
            (
                ToolCallIntent(
                    "write-filter-result", tool.name, json.dumps(payload)
                ),
            ),
            context,
        )
    )[0]
    plan = proposal.directive_payload.plan
    await runtime.decide_plan_step(
        plan,
        step_id="change-start",
        approved=True,
        actor_id="operator",
        action_plan_hash=plan.action_plan_hash,
        session_revision=plan.session_revision,
    )
    await runtime.decide_plan_step(
        plan,
        step_id="change-restart",
        approved=False,
        actor_id="operator",
        action_plan_hash=plan.action_plan_hash,
        session_revision=plan.session_revision,
    )
    approval, authorization = await runtime.approve_plan(
        plan,
        actor_id="operator",
        action_plan_hash=plan.action_plan_hash,
        session_revision=plan.session_revision,
    )

    outcome = await runtime.execute_authorized_plan(
        plan, approval, authorization, context
    )

    assert outcome.result.status is ToolStatus.PARTIAL
    executed = tool.requests[0]
    assert [step.step_id for step in executed.batches[0].write_steps] == [
        "change-start"
    ]
    assert [step.step_id for step in executed.batches[0].verification_steps] == [
        "verify-start"
    ]
