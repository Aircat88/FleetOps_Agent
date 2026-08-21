"""Validated browser-to-Gateway WebSocket frames."""

from __future__ import annotations

from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter


class _Frame(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NewChatFrame(_Frame):
    type: Literal["new_chat"]
    workspace_root: str | None = Field(default=None, max_length=4096)
    mode: Literal["approval_required", "full_auto"] = "approval_required"
    machine_scope: tuple[str, ...] = Field(default=(), max_length=100)
    model_id: str | None = Field(default=None, min_length=1, max_length=256)


class AttachFrame(_Frame):
    type: Literal["attach"]
    session_id: str = Field(min_length=1, max_length=256)


class MessageFrame(_Frame):
    type: Literal["message"]
    session_id: str = Field(min_length=1, max_length=256)
    text: str = Field(min_length=1, max_length=64_000)
    revision: int = Field(ge=1)
    selected_skill_ids: tuple[str, ...] = ()


class CompactFrame(_Frame):
    type: Literal["compact"]
    session_id: str = Field(min_length=1, max_length=256)
    revision: int = Field(ge=1)


class StopFrame(_Frame):
    type: Literal["stop"]
    session_id: str = Field(min_length=1, max_length=256)


class InteractionResponseFrame(_Frame):
    type: Literal["interaction_response"]
    session_id: str = Field(min_length=1, max_length=256)
    revision: int = Field(ge=1)
    interaction_id: str = Field(min_length=1, max_length=256)
    interaction_revision: int = Field(ge=1)
    prepared_action_hash: str | None = Field(default=None, max_length=128)
    response: dict[str, object]


class WorkspaceScopeFrame(_Frame):
    type: Literal["set_workspace_scope"]
    session_id: str = Field(min_length=1, max_length=256)
    revision: int = Field(ge=1)
    workspace_root: str | None = Field(default=None, max_length=4096)
    machine_scope: tuple[str, ...] | None = Field(default=None, max_length=100)
    mode: Literal["approval_required", "full_auto"] | None = None


class SetModelFrame(_Frame):
    type: Literal["set_model"]
    session_id: str = Field(min_length=1, max_length=256)
    revision: int = Field(ge=1)
    model_id: str = Field(min_length=1, max_length=256)


InboundFrame = Annotated[
    Union[
        NewChatFrame,
        AttachFrame,
        MessageFrame,
        CompactFrame,
        StopFrame,
        InteractionResponseFrame,
        WorkspaceScopeFrame,
        SetModelFrame,
    ],
    Field(discriminator="type"),
]

INBOUND_FRAME_ADAPTER = TypeAdapter(InboundFrame)
