"""Inventory-backed stable Tool target resolution boundary."""

from typing import Protocol

from pydantic import BaseModel

from fleetops.agent_runtime.run_context import RunContext
from fleetops.agent_runtime.tools.types import ToolDefinition


class TargetResolutionError(Exception):
    def __init__(self, safe_message: str = "Tool target could not be resolved") -> None:
        self.safe_message = safe_message
        super().__init__(safe_message)


class TargetResolver(Protocol):
    async def resolve(
        self,
        definition: ToolDefinition,
        validated_input: BaseModel,
        run: RunContext,
    ) -> tuple[str, ...]: ...

