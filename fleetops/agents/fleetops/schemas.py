"""FleetOps product request, response, and capability-observation contracts."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from fleetops.agent_runtime.tools.types import ToolStatus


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


class UserInputRequest(BaseModel):
    """Structured payload for the request-user-input control route."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    question: str = Field(min_length=1, max_length=1000)
    missing_fields: tuple[str, ...] = ()

    @field_validator("question")
    @classmethod
    def reject_blank_question(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("question must not be blank")
        return value


class CapabilityObservation(BaseModel):
    """Bounded model-visible result; full data remains in EvidenceStore."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    call_id: str = Field(min_length=1)
    tool_name: str = Field(min_length=1)
    status: ToolStatus
    summary: str
    model_context: str
    error_code: str | None = None
    evidence_refs: tuple[str, ...] = ()
    truncated: bool = False


class FleetOpsResponseStatus(StrEnum):
    ANSWERED = "answered"
    NEEDS_USER_INPUT = "needs_user_input"
    UNABLE_TO_COMPLETE = "unable_to_complete"


class FleetOpsResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: FleetOpsResponseStatus
    answer: str | None = None
    user_input_request: UserInputRequest | None = None
    evidence_refs: tuple[str, ...] = ()
    capability_observations: tuple[CapabilityObservation, ...] = ()
    error_code: str | None = None

    @model_validator(mode="after")
    def validate_status_payload(self) -> FleetOpsResponse:
        if self.status is FleetOpsResponseStatus.NEEDS_USER_INPUT:
            if self.user_input_request is None or self.answer is not None:
                raise ValueError("needs_user_input requires only a user input request")
        elif self.answer is None or self.user_input_request is not None:
            raise ValueError("terminal responses require only an answer")
        if self.status is FleetOpsResponseStatus.UNABLE_TO_COMPLETE:
            if self.error_code is None:
                raise ValueError("unable_to_complete requires an error code")
        elif self.error_code is not None:
            raise ValueError("only unable_to_complete may expose an error code")
        return self


class CapabilityResultPayload(BaseModel):
    """JSON shape sent back to the model as a tool message."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: ToolStatus
    summary: str
    data: dict[str, Any] = Field(default_factory=dict)
    error_code: str | None = None
    evidence_refs: tuple[str, ...] = ()
