"""Deterministically collect the canonical LLM event stream."""

from __future__ import annotations

from collections.abc import AsyncIterable

from fleetops.llm.events import LLMStreamEvent, LLMStreamEventType
from fleetops.llm.types import LLMResponse, LLMToolCall, TokenUsage


class LLMStreamProtocolError(ValueError):
    pass


class LLMStreamCollector:
    def __init__(self) -> None:
        self._started = False
        self._finished = False
        self._response_id: str | None = None
        self._model: str | None = None
        self._text_blocks: dict[str, list[str]] = {}
        self._reasoning_blocks: dict[str, list[str]] = {}
        self._closed_text_blocks: set[str] = set()
        self._closed_reasoning_blocks: set[str] = set()
        self._tool_inputs: dict[str, list[str]] = {}
        self._open_tools: dict[str, str] = {}
        self._tool_calls: list[LLMToolCall] = []
        self._usage = TokenUsage()
        self._finish_reason = None
        self._latency_ms: int | None = None

    def accept(self, event: LLMStreamEvent) -> None:
        if self._finished:
            raise LLMStreamProtocolError("event received after response_finish")
        kind = event.type
        if kind is LLMStreamEventType.RESPONSE_START:
            if self._started:
                raise LLMStreamProtocolError("duplicate response_start")
            self._started = True
            self._response_id = event.response_id
            self._model = event.model
            return
        if not self._started:
            raise LLMStreamProtocolError("event received before response_start")
        if kind is LLMStreamEventType.TEXT_START:
            self._start_block(self._text_blocks, event.block_id)
        elif kind is LLMStreamEventType.TEXT_DELTA:
            self._append_block(
                self._text_blocks, self._closed_text_blocks, event.block_id, event.text
            )
        elif kind is LLMStreamEventType.TEXT_END:
            self._end_block(
                self._text_blocks, self._closed_text_blocks, event.block_id
            )
        elif kind is LLMStreamEventType.REASONING_START:
            self._start_block(self._reasoning_blocks, event.block_id)
        elif kind is LLMStreamEventType.REASONING_DELTA:
            self._append_block(
                self._reasoning_blocks,
                self._closed_reasoning_blocks,
                event.block_id,
                event.text,
            )
        elif kind is LLMStreamEventType.REASONING_END:
            self._end_block(
                self._reasoning_blocks,
                self._closed_reasoning_blocks,
                event.block_id,
            )
        elif kind is LLMStreamEventType.TOOL_INPUT_START:
            assert event.call_id is not None and event.name is not None
            if event.call_id in self._tool_inputs:
                raise LLMStreamProtocolError("duplicate tool_input_start")
            self._tool_inputs[event.call_id] = []
            self._open_tools[event.call_id] = event.name
        elif kind is LLMStreamEventType.TOOL_INPUT_DELTA:
            assert event.call_id is not None and event.text is not None
            if event.call_id not in self._open_tools:
                raise LLMStreamProtocolError("orphan tool_input_delta")
            self._tool_inputs[event.call_id].append(event.text)
        elif kind is LLMStreamEventType.TOOL_INPUT_END:
            assert event.call_id is not None
            if event.call_id not in self._open_tools:
                raise LLMStreamProtocolError("orphan tool_input_end")
            self._open_tools.pop(event.call_id)
        elif kind is LLMStreamEventType.TOOL_CALL:
            assert event.call_id and event.name and event.arguments_json is not None
            if event.call_id in self._open_tools:
                raise LLMStreamProtocolError("tool_call before tool_input_end")
            buffered = "".join(self._tool_inputs.get(event.call_id, ()))
            if buffered != event.arguments_json:
                raise LLMStreamProtocolError("tool_call arguments do not match deltas")
            self._tool_calls.append(
                LLMToolCall(
                    id=event.call_id,
                    name=event.name,
                    arguments_json=event.arguments_json,
                )
            )
        elif kind is LLMStreamEventType.USAGE:
            assert event.usage is not None
            self._usage = event.usage
        elif kind is LLMStreamEventType.RESPONSE_FINISH:
            if self._open_tools:
                raise LLMStreamProtocolError("response finished with open tool input")
            if self._open_blocks():
                raise LLMStreamProtocolError("response finished with open content block")
            self._finished = True
            self._finish_reason = event.finish_reason
            self._usage = event.usage or self._usage
            self._latency_ms = event.latency_ms

    def finish(self) -> LLMResponse:
        if not self._finished or self._model is None or self._latency_ms is None:
            raise LLMStreamProtocolError("stream ended without response_finish")
        text = "".join("".join(parts) for parts in self._text_blocks.values())
        reasoning = "".join(
            "".join(parts) for parts in self._reasoning_blocks.values()
        )
        return LLMResponse(
            text=text or None,
            reasoning_text=reasoning or None,
            tool_calls=tuple(self._tool_calls),
            usage=self._usage,
            finish_reason=self._finish_reason,
            model=self._model,
            latency_ms=self._latency_ms,
            response_id=self._response_id,
        )

    def _start_block(self, blocks: dict[str, list[str]], block_id: str | None) -> None:
        assert block_id is not None
        if block_id in blocks:
            raise LLMStreamProtocolError("duplicate block start")
        blocks[block_id] = []

    def _append_block(
        self,
        blocks: dict[str, list[str]],
        closed: set[str],
        block_id: str | None,
        value: str | None,
    ) -> None:
        assert block_id is not None and value is not None
        if block_id not in blocks or block_id in closed:
            raise LLMStreamProtocolError("orphan block delta")
        blocks[block_id].append(value)

    def _end_block(
        self, blocks: dict[str, list[str]], closed: set[str], block_id: str | None
    ) -> None:
        assert block_id is not None
        if block_id not in blocks or block_id in closed:
            raise LLMStreamProtocolError("orphan block end")
        closed.add(block_id)

    def _open_blocks(self) -> bool:
        return bool(
            set(self._text_blocks) - self._closed_text_blocks
            or set(self._reasoning_blocks) - self._closed_reasoning_blocks
        )


async def collect_stream(events: AsyncIterable[LLMStreamEvent]) -> LLMResponse:
    collector = LLMStreamCollector()
    async for event in events:
        collector.accept(event)
    return collector.finish()
