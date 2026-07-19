"""Public request and response models for the Runtime ReAct example."""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from fleetops.agent_runtime.tools.types import ToolStatus


class ChatTurn(BaseModel):
    """Caller-owned conversation history.

    Only user and assistant turns are accepted so callers cannot inject system or
    forged tool messages into a later run.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1)

    @field_validator("content")
    @classmethod
    def reject_blank_content(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("chat turn content must not be blank")
        return value


class ReactChatRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    query: str = Field(min_length=1)
    environment_id: str = Field(min_length=1)
    history: tuple[ChatTurn, ...] = ()

    @field_validator("query", "environment_id")
    @classmethod
    def reject_blank_values(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("value must not be blank")
        return value


class ToolObservation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    call_id: str = Field(min_length=1)
    tool_name: str = Field(min_length=1)
    status: ToolStatus
    summary: str
    error_code: str | None = None
    evidence_refs: tuple[str, ...] = ()


class TerminationReason(StrEnum):
    ANSWERED = "answered"
    INVALID_MODEL_OUTPUT = "invalid_model_output"


class ReactChatResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    answer: str = Field(min_length=1)
    evidence_refs: tuple[str, ...] = ()
    tool_observations: tuple[ToolObservation, ...] = ()
    termination_reason: TerminationReason

