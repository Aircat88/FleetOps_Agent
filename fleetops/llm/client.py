"""The single asynchronous LLM client protocol."""

from collections.abc import AsyncIterator
from typing import Protocol

from fleetops.llm.events import LLMStreamEvent
from fleetops.llm.types import LLMRequest, ModelCapabilities


class LLMClient(Protocol):
    @property
    def model_id(self) -> str: ...

    @property
    def capabilities(self) -> ModelCapabilities: ...

    def stream(self, request: LLMRequest) -> AsyncIterator[LLMStreamEvent]: ...
