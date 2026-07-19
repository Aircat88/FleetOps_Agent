"""Runtime-visible ToolInvoker and trusted Handler contracts."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import BaseModel

from fleetops.agent_runtime.run_context import RunContext
from fleetops.agent_runtime.tools.types import TargetResult, ToolCallIntent, ToolResult


class ToolInvoker(Protocol):
    async def invoke(
        self, intent: ToolCallIntent, context: RunContext
    ) -> ToolResult: ...


@dataclass(frozen=True, slots=True)
class ToolExecutionContext:
    run_id: str
    actor_id: str
    environment_id: str
    target_ids: tuple[str, ...]
    attempt: int


@dataclass(frozen=True, slots=True)
class ToolHandlerOutput:
    data: Mapping[str, Any]
    model_text: str = field(repr=False)
    raw_output: str | None = field(default=None, repr=False)
    target_results: tuple[TargetResult, ...] = ()


class ToolHandler(Protocol):
    async def __call__(
        self,
        request: BaseModel,
        execution: ToolExecutionContext,
    ) -> ToolHandlerOutput: ...


class TransportError(Exception):
    def __init__(self, safe_message: str = "Tool transport failed") -> None:
        self.safe_message = safe_message
        super().__init__(safe_message)

