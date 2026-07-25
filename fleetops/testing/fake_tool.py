"""Deterministic ToolInvoker and typed service-status fake."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable

from pydantic import BaseModel, ConfigDict, Field

from fleetops.agent_runtime.run_context import RunContext
from fleetops.tools.core.types import ToolCallIntent, ToolDirective, ToolOutcome, ToolResult


class ServiceStatusInput(BaseModel):
    model_config = ConfigDict(frozen=True)

    target_id: str = Field(min_length=1)
    service_name: str = Field(min_length=1)


class ServiceStatusOutput(BaseModel):
    model_config = ConfigDict(frozen=True)

    active: bool
    exit_code: int


class FakeToolRuntime:
    def __init__(self, results: Iterable[ToolResult | ToolOutcome]) -> None:
        self._results = deque(results)
        self.calls: list[tuple[ToolCallIntent, str]] = []

    async def invoke_many(
        self, intents: tuple[ToolCallIntent, ...], context: RunContext
    ) -> tuple[ToolOutcome, ...]:
        context.cancellation.raise_if_cancelled()
        context.budget.check_wall_time()
        context.budget.consume_tool_call()
        outcomes = []
        for intent in intents:
            self.calls.append((intent, context.run_id))
            if not self._results:
                raise AssertionError("FakeToolRuntime result queue exhausted")
            value = self._results.popleft()
            outcomes.append(
                value
                if isinstance(value, ToolOutcome)
                else ToolOutcome(value, ToolDirective.CONTINUE_REASONING)
            )
        return tuple(outcomes)
