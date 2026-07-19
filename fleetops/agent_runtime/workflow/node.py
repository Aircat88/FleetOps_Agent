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
from fleetops.llm.client import LLMClient
from fleetops.llm.errors import LLMCallError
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

    async def call_llm(self, request: LLMRequest) -> LLMResponse:
        run = self.run
        run.cancellation.raise_if_cancelled()
        run.budget.check_wall_time()
        run.budget.consume_llm_call()
        await run.events.emit(
            RuntimeEventType.LLM_STARTED,
            {
                "message_count": len(request.messages),
                "tool_count": len(request.tools),
                "model_id": self._llm.model_id,
            },
        )
        try:
            response = await self._llm.generate(request)
            run.cancellation.raise_if_cancelled()
            run.budget.check_wall_time()
            token_count = response.usage.total_tokens or 0
            try:
                run.budget.add_tokens(token_count)
            except BudgetExceeded:
                await run.events.emit(
                    RuntimeEventType.LLM_COMPLETED,
                    {
                        "model_id": response.model,
                        "finish_reason": response.finish_reason.value,
                        "input_tokens": response.usage.input_tokens,
                        "output_tokens": response.usage.output_tokens,
                        "total_tokens": token_count,
                        "latency_ms": response.latency_ms,
                        "over_budget": True,
                    },
                )
                raise
            await run.events.emit(
                RuntimeEventType.LLM_COMPLETED,
                {
                    "model_id": response.model,
                    "finish_reason": response.finish_reason.value,
                    "input_tokens": response.usage.input_tokens,
                    "output_tokens": response.usage.output_tokens,
                    "total_tokens": token_count,
                    "latency_ms": response.latency_ms,
                    "over_budget": False,
                },
            )
            return response
        except asyncio.CancelledError:
            raise
        except LLMCallError as exc:
            await run.events.emit(
                RuntimeEventType.LLM_FAILED,
                {
                    "category": exc.info.category.value,
                    "status_code": exc.info.status_code,
                },
            )
            raise

