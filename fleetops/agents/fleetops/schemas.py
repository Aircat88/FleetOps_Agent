"""FleetOps product request, response, and capability-observation contracts."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from fleetops.tools.core.types import (
    ToolConvergenceGroup,
    ToolDirective,
    ToolEffectKind,
    ToolErrorCategory,
    ToolProgressKind,
    ToolStatus,
    UserInputRequest,
)
from fleetops.application.services.action_plan_service import ApprovalRequest
from fleetops.application.services.change_ledger import ChangeLedger
from fleetops.agents.fleetops.plan import TaskPlan


class ChatTurn(BaseModel):
    """Caller-owned conversation history without forged system/tool messages."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1)

    @field_validator("content")
    @classmethod
    def reject_blank_content(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("chat turn content must not be blank")
        return value


class FleetOpsRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    query: str = Field(min_length=1)
    environment_id: str = Field(min_length=1)
    history: tuple[ChatTurn, ...] = ()

    @field_validator("query", "environment_id")
    @classmethod
    def reject_whitespace(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("value must not be blank")
        return value


class CapabilityObservation(BaseModel):
    """Bounded projection of the authoritative Session ToolCall."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    call_id: str = Field(min_length=1)
    tool_name: str = Field(min_length=1)
    status: ToolStatus
    summary: str
    model_context: str
    error: ToolErrorPayload | None = None
    evidence_refs: tuple[str, ...] = ()
    truncated: bool = False
    argument_digest: str = Field(default="0" * 64, min_length=64, max_length=64)
    effect_kind: ToolEffectKind = ToolEffectKind.NONE
    progress_kind: ToolProgressKind = ToolProgressKind.NONE
    convergence_group: ToolConvergenceGroup = ToolConvergenceGroup.DEFAULT
    failure_fingerprint: str | None = Field(
        default=None, min_length=64, max_length=64
    )


class FleetOpsResponseStatus(StrEnum):
    ANSWERED = "answered"
    NEEDS_USER_INPUT = "needs_user_input"
    NEEDS_APPROVAL = "needs_approval"
    NEEDS_PLAN_APPROVAL = "needs_plan_approval"
    UNABLE_TO_COMPLETE = "unable_to_complete"


class RemoteWriteState(StrEnum):
    NOT_STARTED = "not_started"
    COMPLETED = "completed"
    UNKNOWN = "unknown"


class RunTerminationPayload(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str = Field(min_length=1)
    action_plan_created: bool
    remote_write_state: RemoteWriteState


class FleetOpsResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: FleetOpsResponseStatus
    answer: str | None = None
    user_input_request: UserInputRequest | None = None
    approval_request: ApprovalRequest | None = None
    task_plan: TaskPlan | None = None
    evidence_refs: tuple[str, ...] = ()
    capability_observations: tuple[CapabilityObservation, ...] = ()
    change_ledger: ChangeLedger = Field(default_factory=ChangeLedger)
    error_code: str | None = None
    termination: RunTerminationPayload | None = None

    @model_validator(mode="after")
    def validate_status_payload(self) -> FleetOpsResponse:
        if self.status is FleetOpsResponseStatus.NEEDS_USER_INPUT:
            if (
                self.user_input_request is None
                or self.answer is not None
                or self.approval_request is not None
                or self.task_plan is not None
            ):
                raise ValueError("needs_user_input requires only a user input request")
        elif self.status is FleetOpsResponseStatus.NEEDS_APPROVAL:
            if (
                self.approval_request is None
                or self.answer is not None
                or self.user_input_request is not None
                or self.task_plan is not None
            ):
                raise ValueError("needs_approval requires only an approval request")
        elif self.status is FleetOpsResponseStatus.NEEDS_PLAN_APPROVAL:
            if (
                self.task_plan is None
                or self.answer is not None
                or self.user_input_request is not None
                or self.approval_request is not None
            ):
                raise ValueError("needs_plan_approval requires only a TaskPlan")
        elif (
            self.answer is None
            or self.user_input_request is not None
            or self.approval_request is not None
            or self.task_plan is not None
        ):
            raise ValueError("terminal responses require only an answer")
        if self.status is FleetOpsResponseStatus.UNABLE_TO_COMPLETE:
            if self.error_code is None or self.termination is None:
                raise ValueError("unable_to_complete requires error and termination details")
        elif self.error_code is not None or self.termination is not None:
            raise ValueError("only unable_to_complete may expose termination details")
        return self


class ToolValidationIssuePayload(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str = Field(min_length=1, max_length=256)
    path: tuple[str | int, ...] = Field(max_length=12)
    message: str = Field(min_length=1, max_length=256)
    correction: str | None = Field(default=None, max_length=256)


class ToolErrorPayload(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str = Field(min_length=1)
    category: ToolErrorCategory
    retryable: bool
    issues: tuple[ToolValidationIssuePayload, ...] = Field(default=(), max_length=5)
    stage: str | None = None
    batch_id: str | None = None
    step_id: str | None = None
    target_id: str | None = None


class CapabilityResultPayload(BaseModel):
    """JSON shape sent back to the model as a tool message."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: ToolStatus
    directive: ToolDirective
    summary: str
    data: dict[str, Any] = Field(default_factory=dict)
    error: ToolErrorPayload | None = None
    evidence_refs: tuple[str, ...] = ()
