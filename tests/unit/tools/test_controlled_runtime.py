from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from pydantic import BaseModel, ConfigDict, Field

from fleetops.agent_runtime.budgets import BudgetLimits, BudgetTracker
from fleetops.agent_runtime.run_context import RunContext, RunSpec
from fleetops.application.ports.policy import CapabilityProtocol, PolicyDecision, PolicyDisposition
from fleetops.application.services.action_plan_service import ActionPlanService, ApprovalError, ApprovalService
from fleetops.application.services.inventory_service import InventoryService, InventoryTargetResolver
from fleetops.application.services.permission_service import FleetOpsPermissionRequestFactory
from fleetops.infrastructure.inventory.yaml_repository import YamlInventoryRepository
from fleetops.infrastructure.shell.tree_sitter_bash import TreeSitterBashParser
from fleetops.testing.fake_event_sink import MemoryEventSink
from fleetops.testing.fake_ports import FakeRedactor, MemoryAuditPort, MemoryEvidencePort, StaticPolicy
from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.registry import ToolRegistry
from fleetops.tools.core.runtime import ToolRuntime
from fleetops.tools.core.types import (
    ToolCallIntent,
    ToolDefinition,
    ToolDirective,
    ToolExecutionContext,
    ToolHandlerOutcome,
    ToolHandlerOutput,
    ToolRisk,
    ToolStatus,
    ToolTargetKind,
)


class ControlledCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    target_ids: tuple[str, ...] = Field(min_length=1)
    shell_dialect: str = "bash"
    command_text: str = Field(min_length=1)
    purpose: str = Field(min_length=1)


class ControlledInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    target_ids: tuple[str, ...] = Field(min_length=1)
    commands: tuple[ControlledCommand, ...] = Field(min_length=1)


class ControlledOutput(BaseModel):
    changed: bool


class RecordingWriteTool(FleetOpsTool):
    name = "linux_controlled_test"
    description = "Test-only generic controlled Shell capability"
    input_model = ControlledInput
    output_model = ControlledOutput

    def __init__(self) -> None:
        self.calls = 0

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
            protocol=CapabilityProtocol.CONTROLLED_SHELL,
            target_kind=ToolTargetKind.HOST_SET,
            allowed_directives=frozenset(
                {ToolDirective.CONTINUE_REASONING, ToolDirective.AWAIT_APPROVAL}
            ),
        )

    async def execute(self, request: BaseModel, context: ToolExecutionContext):
        del request, context
        self.calls += 1
        return ToolHandlerOutcome(
            ToolHandlerOutput({"changed": True}, "Controlled change completed"),
            ToolDirective.CONTINUE_REASONING,
        )


def setup_runtime(*, audit=None):
    inventory = InventoryService(
        YamlInventoryRepository(Path("infra/demo/inventory/demo.yaml")).load()
    )
    tool = RecordingWriteTool()
    registry = ToolRegistry()
    registry.register(tool)
    registry.freeze()
    policy = StaticPolicy(
        PolicyDecision(
            PolicyDisposition.REQUIRE_APPROVAL,
            "write_requires_approval",
            "Exact plan requires approval",
        )
    )
    approvals = ApprovalService()
    runtime = ToolRuntime(
        registry,
        policy,
        InventoryTargetResolver(inventory),
        audit or MemoryAuditPort(),
        MemoryEvidencePort(),
        FakeRedactor(),
        environment_id="demo",
        max_concurrent_tools=2,
        permission_requests=FleetOpsPermissionRequestFactory(
            TreeSitterBashParser(), policy_version=policy.version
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
            "target_ids": ["app-01"],
            "commands": [
                {
                    "target_ids": ["app-01"],
                    "shell_dialect": "bash",
                    "command_text": "supervisorctl restart order-service",
                    "purpose": "restart the unhealthy service",
                }
            ],
        }
    )
    return runtime, tool, context, ToolCallIntent("write-1", tool.name, arguments)


@pytest.mark.asyncio
async def test_unapproved_proposal_never_calls_handler_and_authorization_is_single_use():
    runtime, tool, context, intent = setup_runtime()
    proposal = (await runtime.invoke_many((intent,), context))[0]

    assert proposal.directive is ToolDirective.AWAIT_APPROVAL
    assert proposal.result.status is ToolStatus.SUCCESS
    assert tool.calls == 0
    request = proposal.directive_payload
    plan = request.plan
    approval, authorization = await runtime.approve_plan(
        plan,
        actor_id="operator",
        action_plan_hash=plan.action_plan_hash,
        session_revision=plan.session_revision,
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
