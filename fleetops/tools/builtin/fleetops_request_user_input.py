"""Pause the current turn when only the user can provide required information."""

from pydantic import BaseModel, ConfigDict, Field, field_validator

from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.types import (
    ToolDefinition,
    ToolConvergenceGroup,
    ToolDirective,
    ToolExecutionContext,
    ToolHandlerOutcome,
    ToolHandlerOutput,
    ToolRisk,
    ToolEffectKind,
    ToolProgressKind,
    ToolStatus,
    ToolTargetKind,
    UserInputRequest,
)

TOOL_NAME = "fleetops_request_user_input"
TOOL_DESCRIPTION = (
    "Ask the user for information or a choice that only the user can provide, then "
    "pause the current turn. Use this only when the task cannot safely continue from "
    "the conversation and available Tools. State one concrete question and identify "
    "the missing fields when useful. Do not use this for facts that another Tool can "
    "retrieve."
)


class RequestUserInputInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    question: str = Field(min_length=1, max_length=1000)
    missing_fields: tuple[str, ...] = ()

    @field_validator("question")
    @classmethod
    def reject_blank_question(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("question must not be blank")
        return value


class RequestUserInputOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    question: str
    missing_fields: tuple[str, ...]


class RequestUserInputTool(FleetOpsTool):
    name = TOOL_NAME
    description = TOOL_DESCRIPTION
    input_model = RequestUserInputInput
    output_model = RequestUserInputOutput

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
            progress_kind=ToolProgressKind.USER_INPUT,
            convergence_group=ToolConvergenceGroup.INTERACTION,
            target_kind=ToolTargetKind.NONE,
            allowed_directives=frozenset({ToolDirective.AWAIT_USER_INPUT}),
        )

    async def execute(
        self,
        request: BaseModel,
        context: ToolExecutionContext,
    ) -> ToolHandlerOutcome:
        del context
        assert isinstance(request, RequestUserInputInput)
        output = RequestUserInputOutput(
            question=request.question,
            missing_fields=request.missing_fields,
        )
        return ToolHandlerOutcome(
            output=ToolHandlerOutput(
                data=output.model_dump(mode="json"),
                model_text="Waiting for the user to provide the requested information.",
                status=ToolStatus.SUCCESS,
            ),
            directive=ToolDirective.AWAIT_USER_INPUT,
            directive_payload=UserInputRequest(
                question=request.question,
                missing_fields=request.missing_fields,
            ),
        )


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    del dependencies
    return RequestUserInputTool()
