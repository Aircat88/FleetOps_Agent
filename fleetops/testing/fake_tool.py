"""Deterministic ToolInvoker and typed Phase 0 service-status fake."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable

from pydantic import BaseModel, ConfigDict, Field

from fleetops.agent_runtime.run_context import RunContext
from fleetops.agent_runtime.tools.types import ToolCallIntent, ToolResult


class ServiceStatusInput(BaseModel):
    model_config = ConfigDict(frozen=True)

    target_id: str = Field(min_length=1)
    service_name: str = Field(min_length=1)


class ServiceStatusOutput(BaseModel):
    model_config = ConfigDict(frozen=True)

    active: bool
    exit_code: int


class FakeToolInvoker:
    def __init__(self, results: Iterable[ToolResult]) -> None:
        self._results = deque(results)
        self.calls: list[tuple[ToolCallIntent, str]] = []

    async def invoke(
        self, intent: ToolCallIntent, context: RunContext
    ) -> ToolResult:
        context.cancellation.raise_if_cancelled()
        context.budget.check_wall_time()
        context.budget.consume_tool_call()
        self.calls.append((intent, context.run_id))
        if not self._results:
            raise AssertionError("FakeToolInvoker result queue exhausted")
        return self._results.popleft()
