"""Scripted LLM fake that fails when unexpected calls are made."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterator, Iterable, Sequence

from fleetops.llm.collector import collect_stream
from fleetops.llm.events import (
    LLMStreamEvent,
    reasoning_delta,
    reasoning_end,
    reasoning_start,
    response_finish,
    response_start,
    text_delta,
    text_end,
    text_start,
    tool_call,
    tool_input_delta,
    tool_input_end,
    tool_input_start,
    usage_event,
)
from fleetops.llm.types import (
    LLMRequest,
    LLMResponse,
    ModelCapabilities,
)


class FakeLLM:
    def __init__(
        self,
        responses: Iterable[LLMResponse | Sequence[LLMStreamEvent] | Exception],
        *,
        model_id: str = "fake-model",
        capabilities: ModelCapabilities | None = None,
        gate: asyncio.Event | None = None,
    ) -> None:
        self._responses = deque(responses)
        self._model_id = model_id
        self._capabilities = capabilities or ModelCapabilities(
            tool_calling=False,
            provider_structured_output=False,
            streaming=True,
            context_window_tokens=None,
        )
        self._gate = gate
        self.requests: list[LLMRequest] = []

    @property
    def model_id(self) -> str:
        return self._model_id

    @property
    def capabilities(self) -> ModelCapabilities:
        return self._capabilities

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMStreamEvent]:
        self.requests.append(request)
        if self._gate is not None:
            await self._gate.wait()
        if not self._responses:
            raise AssertionError("FakeLLM response queue exhausted")
        item = self._responses.popleft()
        if isinstance(item, Exception):
            raise item
        events = response_events(item) if isinstance(item, LLMResponse) else item
        for event in events:
            yield event

    async def generate(self, request: LLMRequest) -> LLMResponse:
        return await collect_stream(self.stream(request))


def response_events(response: LLMResponse) -> tuple[LLMStreamEvent, ...]:
    from datetime import datetime, timezone

    events = [
        response_start(
            response.response_id or "fake-response",
            response.model,
            datetime.now(timezone.utc),
        )
    ]
    if response.text:
        events.extend((text_start("text-0"), text_delta("text-0", response.text), text_end("text-0")))
    if response.reasoning_text:
        events.extend((
            reasoning_start("reasoning-0"),
            reasoning_delta("reasoning-0", response.reasoning_text),
            reasoning_end("reasoning-0"),
        ))
    for call in response.tool_calls:
        events.extend((
            tool_input_start(call.id, call.name),
            *(() if not call.arguments_json else (tool_input_delta(call.id, call.arguments_json),)),
            tool_input_end(call.id),
            tool_call(call.id, call.name, call.arguments_json),
        ))
    explicit_usage = bool(
        response.usage.model_fields_set
        & {"input_tokens", "output_tokens", "cached_tokens", "total_tokens"}
    )
    usage = response.usage.model_copy(update={
        "reported": response.usage.reported or explicit_usage,
    })
    events.append(usage_event(usage))
    events.append(response_finish(response.finish_reason, usage, response.latency_ms))
    return tuple(events)
