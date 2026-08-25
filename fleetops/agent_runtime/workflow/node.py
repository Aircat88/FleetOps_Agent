"""Workflow node protocol and governed LLM access."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Generic, Protocol, TypeVar

from fleetops.agent_runtime.budgets import (
    BudgetExceeded,
    DeadlineInsufficient,
    ModelRetryExhausted,
    ModelRequestRejected,
)
from fleetops.agent_runtime.events import RuntimeEventType
from fleetops.agent_runtime.run_context import RunContext
from fleetops.agent_runtime.workflow.types import NodeResult
from fleetops.context.protocol_sanitizer import sanitize_tool_protocol
from fleetops.llm.client import LLMClient
from fleetops.llm.collector import LLMStreamCollector
from fleetops.llm.events import LLMStreamEventType
from fleetops.llm.errors import LLMCallError
from fleetops.llm.retry import LLMRetryPolicy
from fleetops.llm.types import LLMRequest, LLMResponse, ModelCapabilities
from fleetops.llm.json_stream import JsonStringFieldProjector

StateT = TypeVar("StateT")


class WorkflowNode(Protocol, Generic[StateT]):
    async def run(
        self, state: StateT, context: NodeContext
    ) -> NodeResult[StateT]: ...


@dataclass(slots=True)
class NodeContext:
    run: RunContext
    _llm: LLMClient
    _llm_retry: LLMRetryPolicy = LLMRetryPolicy()
    min_llm_start_seconds: float = 15.0
    finalization_reserve_seconds: float = 2.0
    provider_timeout_seconds: float = 60.0

    def __post_init__(self) -> None:
        if min(
            self.min_llm_start_seconds,
            self.finalization_reserve_seconds,
            self.provider_timeout_seconds,
        ) <= 0:
            raise ValueError("LLM timing settings must be positive")

    @property
    def model_capabilities(self) -> ModelCapabilities:
        return self._llm.capabilities

    async def call_llm(self, request: LLMRequest) -> LLMResponse:
        run = self.run
        run.cancellation.raise_if_cancelled()
        run.budget.check_wall_time()
        sanitized = sanitize_tool_protocol(request.messages)
        if sanitized.repairs:
            request = request.model_copy(update={"messages": sanitized.messages})
            await run.events.emit(
                RuntimeEventType.CONTEXT_PROTOCOL_REPAIRED,
                {
                    "repair_count": len(sanitized.repairs),
                    "repairs": list(sanitized.repairs),
                },
            )

        attempt = 1
        while True:
            run.cancellation.raise_if_cancelled()
            run.budget.check_wall_time()
            remaining = run.budget.remaining_wall_seconds()
            required = self.min_llm_start_seconds + self.finalization_reserve_seconds
            if remaining < required:
                raise DeadlineInsufficient
            run.budget.consume_llm_call()
            await run.events.emit(
                RuntimeEventType.LLM_STARTED,
                {
                    "message_count": len(request.messages),
                    "tool_count": len(request.tools),
                    "model_id": self._llm.model_id,
                    "attempt": attempt,
                },
            )
            try:
                deadline_timeout = remaining - self.finalization_reserve_seconds
                timeout = min(
                    self.provider_timeout_seconds,
                    deadline_timeout,
                )
                response, streamed_content = await self._consume_stream(
                    request, timeout=timeout
                )
            except asyncio.CancelledError:
                raise
            except TimeoutError as exc:
                await run.events.emit(
                    RuntimeEventType.LLM_FAILED,
                    {
                        "category": "timeout",
                        "status_code": None,
                        "attempt": attempt,
                        "will_retry": False,
                    },
                )
                if deadline_timeout < self.provider_timeout_seconds:
                    raise DeadlineInsufficient from exc
                raise ModelRetryExhausted from exc
            except LLMCallError as exc:
                retry_number = attempt
                streamed_content = bool(getattr(exc, "streamed_content", False))
                delay = (
                    None
                    if streamed_content
                    else self._llm_retry.delay_for(exc.info, retry_number)
                )
                deadline_blocked = (
                    delay is not None and delay > self._retry_wait_available()
                )
                await run.events.emit(
                    RuntimeEventType.LLM_FAILED,
                    {
                        "category": exc.info.category.value,
                        "status_code": exc.info.status_code,
                        "attempt": attempt,
                        "will_retry": delay is not None and not deadline_blocked,
                    },
                )
                if deadline_blocked:
                    raise DeadlineInsufficient from exc
                if delay is None:
                    if not exc.info.retryable:
                        raise ModelRequestRejected(
                            exc.info.safe_message,
                            category=exc.info.category.value,
                            provider_code=exc.info.provider_code,
                        ) from exc
                    raise ModelRetryExhausted from exc
                await run.events.emit(
                    RuntimeEventType.LLM_RETRY_WAIT_STARTED,
                    {
                        "category": exc.info.category.value,
                        "retry_number": retry_number,
                        "delay_seconds": delay,
                    },
                )
                await self._wait_for_retry(delay)
                attempt += 1
                continue

            run.cancellation.raise_if_cancelled()
            run.budget.check_wall_time()
            run.usage.record_llm(
                input_tokens=response.usage.input_tokens,
                output_tokens=response.usage.output_tokens,
                cached_tokens=response.usage.cached_tokens,
                latency_ms=response.latency_ms,
                usage_reported=response.usage.reported,
            )
            token_count = response.usage.total_tokens or 0
            try:
                run.budget.add_tokens(token_count)
            except BudgetExceeded:
                await self._emit_llm_completed(response, token_count, over_budget=True)
                raise
            await self._emit_llm_completed(response, token_count, over_budget=False)
            return response

    async def _consume_stream(
        self, request: LLMRequest, *, timeout: float
    ) -> tuple[LLMResponse, bool]:
        stream = self._llm.stream(request)
        collector = LLMStreamCollector()
        streamed_content = False
        reasoning_chunks: list[str] = []
        reasoning_outcome = "interrupted"
        tool_names: dict[str, str] = {}
        presentation_fields = {
            spec.name: spec.presentation_text_field
            for spec in request.tools if spec.presentation_text_field is not None
        }
        presentation_streams: dict[str, JsonStringFieldProjector] = {}
        try:
            async with asyncio.timeout(timeout):
                async for event in stream:
                    self.run.cancellation.raise_if_cancelled()
                    self.run.budget.check_wall_time()
                    collector.accept(event)
                    if event.type is LLMStreamEventType.TEXT_DELTA:
                        streamed_content = True
                        await self.run.events.emit(
                            RuntimeEventType.LLM_TEXT_DELTA,
                            {"block_id": event.block_id, "text": event.text},
                        )
                    elif event.type is LLMStreamEventType.REASONING_DELTA:
                        streamed_content = True
                        assert event.text is not None
                        reasoning_chunks.append(event.text)
                        await self.run.events.emit(
                            RuntimeEventType.LLM_REASONING_DELTA,
                            {"block_id": event.block_id, "text": event.text},
                        )
                    elif event.type is LLMStreamEventType.REASONING_END:
                        await self.run.events.emit(
                            RuntimeEventType.LLM_REASONING_END,
                            {"block_id": event.block_id},
                        )
                    elif event.type is LLMStreamEventType.TOOL_INPUT_START:
                        streamed_content = True
                        assert event.call_id is not None and event.name is not None
                        tool_names[event.call_id] = event.name
                        field = presentation_fields.get(event.name)
                        if field is not None:
                            presentation_streams[event.call_id] = JsonStringFieldProjector(field)
                        await self.run.events.emit(
                            RuntimeEventType.LLM_TOOL_INPUT_STARTED,
                            {"call_id": event.call_id, "tool_name": event.name},
                        )
                    elif event.type is LLMStreamEventType.TOOL_INPUT_DELTA:
                        assert event.call_id is not None and event.text is not None
                        projector = presentation_streams.get(event.call_id)
                        if projector is not None:
                            delta = projector.feed(event.text)
                            if delta:
                                streamed_content = True
                                await self.run.events.emit(
                                    RuntimeEventType.LLM_TEXT_DELTA,
                                    {
                                        "block_id": f"completion:{event.call_id}",
                                        "text": delta,
                                    },
                                )
                    elif event.type is LLMStreamEventType.TOOL_INPUT_END:
                        await self.run.events.emit(
                            RuntimeEventType.LLM_TOOL_INPUT_COMPLETED,
                            {
                                "call_id": event.call_id,
                                "tool_name": tool_names.get(event.call_id or ""),
                            },
                        )
            reasoning_outcome = "completed"
            return collector.finish(), streamed_content
        except TimeoutError:
            reasoning_outcome = "timeout"
            raise
        except LLMCallError as exc:
            reasoning_outcome = exc.info.category.value
            if streamed_content:
                setattr(exc, "streamed_content", True)
            raise
        finally:
            try:
                if reasoning_chunks:
                    reasoning = "".join(reasoning_chunks)
                    await self.run.events.emit(
                        RuntimeEventType.LLM_REASONING_SUMMARY,
                        {
                            "text": reasoning,
                            "delta_count": len(reasoning_chunks),
                            "character_count": len(reasoning),
                            "utf8_byte_count": len(reasoning.encode("utf-8")),
                            "outcome": reasoning_outcome,
                        },
                    )
            finally:
                close = getattr(stream, "aclose", None)
                if close is not None:
                    await close()

    async def _wait_for_retry(self, delay: float) -> None:
        run = self.run
        run.cancellation.raise_if_cancelled()
        run.budget.check_wall_time()
        available = self._retry_wait_available()
        if available <= 0 or delay > available:
            raise DeadlineInsufficient
        wait_seconds = delay
        if wait_seconds <= 0:
            run.budget.check_wall_time()
            return
        try:
            await asyncio.wait_for(run.cancellation.wait(), timeout=wait_seconds)
        except TimeoutError:
            run.budget.check_wall_time()
            return
        run.cancellation.raise_if_cancelled()

    def _retry_wait_available(self) -> float:
        return self.run.budget.remaining_wall_seconds() - (
            self.min_llm_start_seconds + self.finalization_reserve_seconds
        )

    async def _emit_llm_completed(
        self, response: LLMResponse, token_count: int, *, over_budget: bool
    ) -> None:
        await self.run.events.emit(
            RuntimeEventType.LLM_COMPLETED,
            {
                "model_id": response.model,
                "finish_reason": response.finish_reason.value,
                "input_tokens": response.usage.input_tokens,
                "output_tokens": response.usage.output_tokens,
                "cached_tokens": response.usage.cached_tokens,
                "usage_reported": response.usage.reported,
                "total_tokens": token_count,
                "latency_ms": response.latency_ms,
                "over_budget": over_budget,
            },
        )
