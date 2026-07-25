"""Workflow node protocol and governed LLM access."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Generic, Protocol, TypeVar

from fleetops.agent_runtime.budgets import BudgetExceeded
from fleetops.agent_runtime.events import RuntimeEventType
from fleetops.agent_runtime.run_context import RunContext
from fleetops.agent_runtime.tools.invoker import ToolInvoker
from fleetops.agent_runtime.workflow.types import NodeResult
from fleetops.context.protocol_sanitizer import sanitize_tool_protocol
from fleetops.llm.client import LLMClient
from fleetops.llm.errors import LLMCallError
from fleetops.llm.retry import LLMRetryPolicy
from fleetops.llm.types import LLMRequest, LLMResponse

StateT = TypeVar("StateT")


class WorkflowNode(Protocol, Generic[StateT]):
    async def run(
        self, state: StateT, context: NodeContext
    ) -> NodeResult[StateT]: ...


@dataclass(slots=True)
class NodeContext:
    run: RunContext
    tools: ToolInvoker
    _llm: LLMClient
    _llm_retry: LLMRetryPolicy = LLMRetryPolicy()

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
                response = await self._llm.generate(request)
            except asyncio.CancelledError:
                raise
            except LLMCallError as exc:
                retry_number = attempt
                delay = self._llm_retry.delay_for(exc.info, retry_number)
                await run.events.emit(
                    RuntimeEventType.LLM_FAILED,
                    {
                        "category": exc.info.category.value,
                        "status_code": exc.info.status_code,
                        "attempt": attempt,
                        "will_retry": delay is not None,
                    },
                )
                if delay is None:
                    raise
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
            token_count = response.usage.total_tokens or 0
            try:
                run.budget.add_tokens(token_count)
            except BudgetExceeded:
                await self._emit_llm_completed(response, token_count, over_budget=True)
                raise
            await self._emit_llm_completed(response, token_count, over_budget=False)
            return response

    async def _wait_for_retry(self, delay: float) -> None:
        run = self.run
        run.cancellation.raise_if_cancelled()
        run.budget.check_wall_time()
        wait_seconds = min(delay, run.budget.remaining_wall_seconds())
        if wait_seconds <= 0:
            run.budget.check_wall_time()
            return
        try:
            await asyncio.wait_for(run.cancellation.wait(), timeout=wait_seconds)
        except TimeoutError:
            run.budget.check_wall_time()
            return
        run.cancellation.raise_if_cancelled()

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
                "total_tokens": token_count,
                "latency_ms": response.latency_ms,
                "over_budget": over_budget,
            },
        )
