"""Minimal base class implemented by every model-visible Tool."""

from abc import ABC, abstractmethod
from typing import ClassVar

from pydantic import BaseModel

from fleetops.tools.core.types import (
    ToolDefinition,
    ToolExecutionContext,
    ToolHandlerOutcome,
)
from fleetops.llm.types import LLMToolSpec


class FleetOpsTool(ABC):
    name: ClassVar[str]
    description: ClassVar[str]
    input_model: ClassVar[type[BaseModel]]
    output_model: ClassVar[type[BaseModel]]

    @abstractmethod
    def get_definition(self) -> ToolDefinition: ...

    def get_llm_spec(self) -> LLMToolSpec:
        return self.get_definition().to_llm_spec()

    @abstractmethod
    async def execute(
        self,
        request: BaseModel,
        context: ToolExecutionContext,
    ) -> ToolHandlerOutcome: ...
