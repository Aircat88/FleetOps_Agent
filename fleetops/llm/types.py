"""Provider-neutral LLM boundary models.

Adapted from internal reference:
design_guidelines/参考代码/hello_agents/core/message.py and llm_response.py.
FleetOps changes: frozen boundary models, one response type, strict message
validation, and no provider metadata or shared call statistics.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal, TypeAlias

from pydantic import BaseModel, ConfigDict, Field, model_validator


class LLMRole(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class LLMTextPart(BaseModel):
    """Provider-neutral text content.

    Text is deliberately a separate part instead of being concatenated with
    media metadata.  This preserves the order the user supplied to the model.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    type: Literal["text"] = "text"
    text: str


class LLMMediaPart(BaseModel):
    """A reference to a managed attachment, never the attachment bytes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    type: Literal["media"] = "media"
    attachment_id: str = Field(min_length=1)
    media_type: str = Field(min_length=1)
    filename: str = Field(min_length=1)
    source_label: str = Field(min_length=1)
    trust: Literal["untrusted_external"] = "untrusted_external"


LLMContentPart: TypeAlias = LLMTextPart | LLMMediaPart


class LLMToolCall(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str = Field(min_length=1)
    name: str = Field(pattern=r"^[a-z][a-z0-9_]{2,63}$")
    arguments_json: str = Field(repr=False)


class LLMMessage(BaseModel):
    model_config = ConfigDict(frozen=True)

    role: LLMRole
    content: str | None = Field(default=None, repr=False)
    parts: tuple[LLMContentPart, ...] = ()
    reasoning_content: str | None = Field(default=None, repr=False)
    tool_call_id: str | None = None
    tool_calls: tuple[LLMToolCall, ...] = ()

    @model_validator(mode="after")
    def validate_role_fields(self) -> LLMMessage:
        # Keep the legacy ``content=...`` constructor source compatible while
        # normalising every request to ordered content parts at the boundary.
        if self.content is not None and not self.parts:
            object.__setattr__(self, "parts", (LLMTextPart(text=self.content),))
        if self.parts and self.content is not None and "parts" not in self.model_fields_set:
            # ``content`` is a compatibility projection.  It must agree with
            # text-only parts, otherwise provider adapters could silently send
            # two divergent versions of the same user message.
            text = "".join(part.text for part in self.parts if isinstance(part, LLMTextPart))
            if all(isinstance(part, LLMTextPart) for part in self.parts) and text != self.content:
                raise ValueError("message content and parts disagree")
        if self.role is LLMRole.TOOL:
            if not self.tool_call_id:
                raise ValueError("tool messages require tool_call_id")
            if self.content is None:
                raise ValueError("tool messages require content")
            if self.tool_calls:
                raise ValueError("tool messages cannot contain tool_calls")
            return self

        if self.tool_call_id is not None:
            raise ValueError("only tool messages may set tool_call_id")
        if self.role is not LLMRole.ASSISTANT and self.tool_calls:
            raise ValueError("only assistant messages may contain tool_calls")
        if self.content is None and not self.parts and not (
            self.role is LLMRole.ASSISTANT and self.tool_calls
        ):
            raise ValueError("message content is required")
        return self

    @property
    def content_parts(self) -> tuple[LLMContentPart, ...]:
        return self.parts


class LLMToolSpec(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{2,63}$")
    description: str
    input_schema: dict[str, Any]
    presentation_text_field: str | None = Field(default=None, exclude=True)


class TokenUsage(BaseModel):
    model_config = ConfigDict(frozen=True)

    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    cached_tokens: int = Field(default=0, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)
    reported: bool = False

    @model_validator(mode="after")
    def fill_total(self) -> TokenUsage:
        if self.total_tokens is None:
            object.__setattr__(
                self, "total_tokens", self.input_tokens + self.output_tokens
            )
        return self


class FinishReason(StrEnum):
    STOP = "stop"
    TOOL_CALLS = "tool_calls"
    LENGTH = "length"
    CONTENT_FILTER = "content_filter"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


DEFAULT_CONTEXT_WINDOW_TOKENS = 256_000


class LLMResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str | None = Field(default=None, repr=False)
    reasoning_text: str | None = Field(default=None, repr=False)
    tool_calls: tuple[LLMToolCall, ...] = ()
    usage: TokenUsage = Field(default_factory=TokenUsage)
    finish_reason: FinishReason = FinishReason.UNKNOWN
    model: str = Field(min_length=1)
    latency_ms: int = Field(ge=0)
    response_id: str | None = None


@dataclass(frozen=True, slots=True)
class ModelCapabilities:
    tool_calling: bool
    provider_structured_output: bool
    streaming: bool
    context_window_tokens: int | None = DEFAULT_CONTEXT_WINDOW_TOKENS
    max_output_tokens: int | None = None
    # Attachment capability is closed-world: all values default to false and
    # must be explicitly declared by the model registry/provider metadata.
    attachments: bool = False
    input_text: bool = False
    input_image: bool = False
    input_pdf: bool = False
    input_audio: bool = False
    provider_file_api: bool = False
    accepted_mime_types: tuple[str, ...] = ()
    attachment_transports: tuple[Literal["media_part", "provider_file", "text_extract"], ...] = ()

    def __post_init__(self) -> None:
        if self.context_window_tokens is None:
            object.__setattr__(
                self, "context_window_tokens", DEFAULT_CONTEXT_WINDOW_TOKENS
            )
        elif self.context_window_tokens <= 0:
            raise ValueError("context_window_tokens must be positive")
        if self.max_output_tokens is not None and self.max_output_tokens <= 0:
            raise ValueError("max_output_tokens must be positive")
        if len(set(self.accepted_mime_types)) != len(self.accepted_mime_types):
            raise ValueError("accepted_mime_types must be unique")
        if any("/" not in value or not value.strip() for value in self.accepted_mime_types):
            raise ValueError("accepted_mime_types must contain MIME values")
        if len(set(self.attachment_transports)) != len(self.attachment_transports):
            raise ValueError("attachment_transports must be unique")

    @property
    def input(self) -> dict[str, bool]:
        """JSON-friendly modality projection used by WebUI/model snapshots."""
        return {
            "text": self.input_text,
            "image": self.input_image,
            "pdf": self.input_pdf,
            "audio": self.input_audio,
        }

    def accepts_mime(self, media_type: str) -> bool:
        if not self.accepted_mime_types:
            return True
        return any(
            media_type == item or (item.endswith("/*") and media_type.startswith(item[:-1]))
            for item in self.accepted_mime_types
        )


class LLMRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    messages: tuple[LLMMessage, ...] = Field(min_length=1)
    tools: tuple[LLMToolSpec, ...] = ()
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_output_tokens: int | None = Field(default=None, gt=0)
    tool_choice: Literal["auto", "none", "required"] = "auto"

    @model_validator(mode="after")
    def validate_tool_choice(self) -> LLMRequest:
        if self.tool_choice == "required" and not self.tools:
            raise ValueError("tool_choice='required' requires at least one tool")
        return self
