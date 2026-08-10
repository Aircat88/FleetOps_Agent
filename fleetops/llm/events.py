"""Provider-neutral events for one streamed LLM response."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from fleetops.llm.types import FinishReason, TokenUsage


class LLMStreamEventType(StrEnum):
    RESPONSE_START = "response_start"
    TEXT_START = "text_start"
    TEXT_DELTA = "text_delta"
    TEXT_END = "text_end"
    REASONING_START = "reasoning_start"
    REASONING_DELTA = "reasoning_delta"
    REASONING_END = "reasoning_end"
    TOOL_INPUT_START = "tool_input_start"
    TOOL_INPUT_DELTA = "tool_input_delta"
    TOOL_INPUT_END = "tool_input_end"
    TOOL_CALL = "tool_call"
    USAGE = "usage"
    RESPONSE_FINISH = "response_finish"


@dataclass(frozen=True, slots=True)
class LLMStreamEvent:
    type: LLMStreamEventType
    response_id: str | None = None
    model: str | None = None
    started_at: datetime | None = None
    block_id: str | None = None
    text: str | None = None
    call_id: str | None = None
    name: str | None = None
    arguments_json: str | None = None
    usage: TokenUsage | None = None
    finish_reason: FinishReason | None = None
    latency_ms: int | None = None

    def __post_init__(self) -> None:
        required = {
            LLMStreamEventType.RESPONSE_START: (
                "response_id",
                "model",
                "started_at",
            ),
            LLMStreamEventType.TEXT_START: ("block_id",),
            LLMStreamEventType.TEXT_DELTA: ("block_id", "text"),
            LLMStreamEventType.TEXT_END: ("block_id",),
            LLMStreamEventType.REASONING_START: ("block_id",),
            LLMStreamEventType.REASONING_DELTA: ("block_id", "text"),
            LLMStreamEventType.REASONING_END: ("block_id",),
            LLMStreamEventType.TOOL_INPUT_START: ("call_id", "name"),
            LLMStreamEventType.TOOL_INPUT_DELTA: ("call_id", "text"),
            LLMStreamEventType.TOOL_INPUT_END: ("call_id",),
            LLMStreamEventType.TOOL_CALL: ("call_id", "name", "arguments_json"),
            LLMStreamEventType.USAGE: ("usage",),
            LLMStreamEventType.RESPONSE_FINISH: (
                "finish_reason",
                "usage",
                "latency_ms",
            ),
        }[self.type]
        for name in required:
            if getattr(self, name) is None:
                raise ValueError(f"{self.type.value} requires {name}")
        if self.type in {
            LLMStreamEventType.TEXT_DELTA,
            LLMStreamEventType.REASONING_DELTA,
            LLMStreamEventType.TOOL_INPUT_DELTA,
        } and not self.text:
            raise ValueError(f"{self.type.value} text must not be empty")
        if self.latency_ms is not None and self.latency_ms < 0:
            raise ValueError("latency_ms must not be negative")
        if self.type is LLMStreamEventType.RESPONSE_START:
            if not self.response_id or not self.model:
                raise ValueError("response_start identifiers must not be empty")
            assert self.started_at is not None
            if (
                self.started_at.tzinfo is None
                or self.started_at.utcoffset() != timedelta(0)
            ):
                raise ValueError("response_start started_at must be UTC aware")


def response_start(
    response_id: str, model: str, started_at: datetime
) -> LLMStreamEvent:
    return LLMStreamEvent(
        LLMStreamEventType.RESPONSE_START,
        response_id=response_id,
        model=model,
        started_at=started_at,
    )


def text_start(block_id: str) -> LLMStreamEvent:
    return LLMStreamEvent(LLMStreamEventType.TEXT_START, block_id=block_id)


def text_delta(block_id: str, text: str) -> LLMStreamEvent:
    return LLMStreamEvent(
        LLMStreamEventType.TEXT_DELTA, block_id=block_id, text=text
    )


def text_end(block_id: str) -> LLMStreamEvent:
    return LLMStreamEvent(LLMStreamEventType.TEXT_END, block_id=block_id)


def reasoning_start(block_id: str) -> LLMStreamEvent:
    return LLMStreamEvent(LLMStreamEventType.REASONING_START, block_id=block_id)


def reasoning_delta(block_id: str, text: str) -> LLMStreamEvent:
    return LLMStreamEvent(
        LLMStreamEventType.REASONING_DELTA, block_id=block_id, text=text
    )


def reasoning_end(block_id: str) -> LLMStreamEvent:
    return LLMStreamEvent(LLMStreamEventType.REASONING_END, block_id=block_id)


def tool_input_start(call_id: str, name: str) -> LLMStreamEvent:
    return LLMStreamEvent(
        LLMStreamEventType.TOOL_INPUT_START, call_id=call_id, name=name
    )


def tool_input_delta(call_id: str, text: str) -> LLMStreamEvent:
    return LLMStreamEvent(
        LLMStreamEventType.TOOL_INPUT_DELTA, call_id=call_id, text=text
    )


def tool_input_end(call_id: str) -> LLMStreamEvent:
    return LLMStreamEvent(LLMStreamEventType.TOOL_INPUT_END, call_id=call_id)


def tool_call(call_id: str, name: str, arguments_json: str) -> LLMStreamEvent:
    return LLMStreamEvent(
        LLMStreamEventType.TOOL_CALL,
        call_id=call_id,
        name=name,
        arguments_json=arguments_json,
    )


def usage_event(value: TokenUsage) -> LLMStreamEvent:
    return LLMStreamEvent(LLMStreamEventType.USAGE, usage=value)


def response_finish(
    reason: FinishReason, value: TokenUsage, latency_ms: int
) -> LLMStreamEvent:
    return LLMStreamEvent(
        LLMStreamEventType.RESPONSE_FINISH,
        finish_reason=reason,
        usage=value,
        latency_ms=latency_ms,
    )
