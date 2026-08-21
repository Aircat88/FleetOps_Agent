"""Run-snapshot-scoped reads of user-imported Skill documentation."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from fleetops.application.services.skill_service import SkillService, SkillServiceError
from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.types import (
    RepairOwner,
    RetryPolicy,
    ToolConvergenceGroup,
    ToolDefinition,
    ToolEffectKind,
    ToolErrorCategory,
    ToolErrorInfo,
    ToolExecutionContext,
    ToolHandlerOutput,
    ToolProgressKind,
    ToolRisk,
    ToolStatus,
    ToolTargetKind,
)


TOOL_NAME = "read_skill"


class ReadSkillInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    skill_id: str = Field(min_length=3, max_length=80, pattern=r"^sk_[0-9a-f]{64}$")
    resource_kind: Literal["skill", "reference"] = "skill"
    reference_path: str | None = Field(default=None, min_length=1, max_length=1024)
    offset: int = Field(default=0, ge=0)
    line_limit: int = Field(default=500, ge=1, le=500)
    byte_limit: int = Field(default=16_384, ge=256, le=16_384)


class ReadSkillOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    skill_id: str | None = None
    version: str | None = None
    content_sha256: str | None = None
    resource_name: str | None = None
    text: str = ""
    total_lines: int = 0
    next_offset: int | None = None
    truncated: bool = False


class ReadSkillTool(FleetOpsTool):
    name = TOOL_NAME
    description = (
        "Read the Markdown body or a UTF-8 references/ file for a Skill that was "
        "frozen into the current Run. Skill packages never grant execution privileges."
    )
    input_model = ReadSkillInput
    output_model = ReadSkillOutput

    def __init__(self, skills: SkillService) -> None:
        self._skills = skills

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name, description=self.description, input_model=self.input_model,
            output_model=self.output_model, read_only=True, concurrency_safe=True,
            exclusive=False, idempotent=True, risk=ToolRisk.LOW, timeout_seconds=10,
            effect_kind=ToolEffectKind.READ, progress_kind=ToolProgressKind.INVESTIGATION,
            convergence_group=ToolConvergenceGroup.CONTEXT, target_kind=ToolTargetKind.NONE,
            operation_family="skill.read", scope_description="Run-snapshot Skill documentation",
            authority_owner="skill_service",
        )

    async def execute(self, request: BaseModel, context: ToolExecutionContext) -> ToolHandlerOutput:
        assert isinstance(request, ReadSkillInput)
        try:
            value = await self._skills.read_for_run(
                run_id=context.run_id, source_call_id=context.call_id or "unknown",
                skill_id=request.skill_id, resource_kind=request.resource_kind,
                reference_path=request.reference_path, offset=request.offset,
                line_limit=request.line_limit, byte_limit=request.byte_limit,
            )
        except SkillServiceError as exc:
            return ToolHandlerOutput(
                data=ReadSkillOutput().model_dump(mode="json"),
                model_text=exc.safe_message,
                status=ToolStatus.FAILED,
                error=ToolErrorInfo(
                    exc.code, ToolErrorCategory.VALIDATION, exc.safe_message,
                    failed_precondition="skill_snapshot_and_content_available",
                    repair_owner=RepairOwner.MODEL,
                    retry_policy=RetryPolicy.AFTER_FACT_CHANGE,
                    required_change="Use a Skill ID and resource available in this Run snapshot.",
                ),
            )
        output = ReadSkillOutput(**value)
        return ToolHandlerOutput(
            data=output.model_dump(mode="json"), model_text=output.text,
            raw_output=output.text, status=ToolStatus.SUCCESS,
        )


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    if dependencies.skills is None:
        raise ValueError("Skill service is not configured")
    return ReadSkillTool(dependencies.skills)
