"""Maintain an optional semantic task record for the current user goal."""

from __future__ import annotations

from typing import cast

from pydantic import BaseModel, ConfigDict

from fleetops.agents.fleetops.plan import (
    PersistedTaskRecord,
    TaskRecordPersistence,
    UpdateTaskRecordInput,
)
from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.types import (
    ToolConvergenceGroup,
    ToolDefinition,
    ToolEffectKind,
    ToolExecutionContext,
    ToolHandlerOutput,
    ToolProgressKind,
    ToolRisk,
    ToolStatus,
    ToolTargetKind,
)

TOOL_NAME = "update_task_record"
TOOL_DESCRIPTION = (
    "Create or update the optional semantic task record for a complex current goal. "
    "Use it only when explicit steps materially help track a longer task. It records "
    "goal, step status, and verification intent; it never authorizes actions, changes "
    "Session scope, or replaces the exact approval required by an effectful Tool. "
    "Do not include IDs, revisions, hashes, approval state, or other Runtime metadata."
)


class UpdateTaskRecordOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    goal: str
    step_count: int


class UpdateTaskRecordTool(FleetOpsTool):
    name = TOOL_NAME
    description = TOOL_DESCRIPTION
    input_model = UpdateTaskRecordInput
    output_model = UpdateTaskRecordOutput

    def __init__(self, persistence: TaskRecordPersistence) -> None:
        self._persistence = persistence

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name,
            description=self.description,
            input_model=self.input_model,
            output_model=self.output_model,
            read_only=True,
            concurrency_safe=False,
            exclusive=True,
            idempotent=False,
            risk=ToolRisk.LOW,
            timeout_seconds=5.0,
            effect_kind=ToolEffectKind.NONE,
            progress_kind=ToolProgressKind.PLAN,
            convergence_group=ToolConvergenceGroup.CONTEXT,
            target_kind=ToolTargetKind.NONE,
            operation_family="session.task_record",
            scope_description="Update optional semantic task progress",
            authority_owner="session_store",
        )

    async def execute(
        self,
        request: BaseModel,
        context: ToolExecutionContext,
    ) -> ToolHandlerOutput:
        assert isinstance(request, UpdateTaskRecordInput)
        if context.session_id is None or context.root_user_message_id is None:
            raise ValueError("TaskRecord requires a persistent root user message")
        record: PersistedTaskRecord = await self._persistence.update_task_record(
            context.session_id,
            context.root_user_message_id,
            request,
        )
        output = UpdateTaskRecordOutput(
            goal=record.content.goal,
            step_count=len(record.content.steps),
        )
        return ToolHandlerOutput(
            data=output.model_dump(mode="json"),
            model_text=(
                f"Updated the optional task record to revision {record.revision} "
                f"with {len(record.content.steps)} steps."
            ),
            status=ToolStatus.SUCCESS,
        )


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    if dependencies.task_records is None:
        raise ValueError("update_task_record requires TaskRecord persistence")
    return UpdateTaskRecordTool(
        cast(TaskRecordPersistence, dependencies.task_records)
    )
