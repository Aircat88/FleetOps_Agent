"""Trusted structured TaskPlan submission entry point."""

from datetime import datetime, timezone
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from fleetops.agents.fleetops.plan import TaskPlan, TaskPlanStep, TaskPlanStatus, TaskPlanPresenter
from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.types import (
    ToolConvergenceGroup, ToolDefinition, ToolDirective, ToolEffectKind,
    ToolExecutionContext, ToolHandlerOutcome, ToolHandlerOutput, ToolProgressKind,
    ToolRisk, ToolStatus, ToolTargetKind,
)

TOOL_NAME = "fleetops_present_plan"


class PresentPlanInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    goal: str = Field(min_length=1, max_length=4000)
    revision: int = Field(ge=1)
    steps: tuple[TaskPlanStep, ...] = Field(min_length=1, max_length=100)


class PresentPlanOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    plan_id: str
    revision: int
    plan_hash: str
    status: TaskPlanStatus


class PresentPlanTool(FleetOpsTool):
    name = TOOL_NAME
    description = "Bind a structured TaskPlan to the current suspended write call. Use only after a write Tool requests a TaskPlan."
    input_model = PresentPlanInput
    output_model = PresentPlanOutput

    def __init__(self, presenter: TaskPlanPresenter) -> None:
        self._presenter = presenter

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name, description=self.description, input_model=self.input_model,
            output_model=self.output_model, read_only=True, concurrency_safe=False,
            exclusive=True, idempotent=False, risk=ToolRisk.LOW, timeout_seconds=10,
            effect_kind=ToolEffectKind.NONE, progress_kind=ToolProgressKind.PLAN,
            convergence_group=ToolConvergenceGroup.INTERACTION, target_kind=ToolTargetKind.NONE,
            operation_family="session.plan", scope_description="current Session",
            allowed_directives=frozenset({
                ToolDirective.RESUME_TASK_PLAN,
                ToolDirective.AWAIT_PLAN_APPROVAL,
            }),
        )

    async def execute(self, request: BaseModel, context: ToolExecutionContext) -> ToolHandlerOutcome:
        assert isinstance(request, PresentPlanInput)
        if context.session_id is None:
            raise ValueError("TaskPlan requires a Session")
        if context.workspace_root is None:
            raise ValueError("TaskPlan requires a trusted workspace root")
        machine_scope = tuple(sorted({
            machine_id
            for step in request.steps
            for machine_id in step.machine_ids
        }))
        plan = TaskPlan(
            plan_id=uuid4().hex, session_id=context.session_id, revision=request.revision,
            goal=request.goal, workspace_root=context.workspace_root,
            machine_scope=machine_scope, steps=request.steps,
            created_at=datetime.now(timezone.utc),
        )
        stored = await self._presenter.present_task_plan(
            plan, source_run_id=context.run_id
        )
        output = PresentPlanOutput(plan_id=stored.plan_id, revision=stored.revision, plan_hash=stored.content_hash, status=stored.status)
        directive = (
            ToolDirective.RESUME_TASK_PLAN
            if stored.status is TaskPlanStatus.APPROVED
            else ToolDirective.AWAIT_PLAN_APPROVAL
        )
        return ToolHandlerOutcome(
            ToolHandlerOutput(data=output.model_dump(mode="json"), model_text=f"TaskPlan {stored.plan_id} revision {stored.revision} recorded ({stored.status.value}).", status=ToolStatus.SUCCESS),
            directive,
            stored,
        )


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    if dependencies.task_plans is None:
        raise ValueError("TaskPlan presenter is not configured")
    return PresentPlanTool(dependencies.task_plans)
