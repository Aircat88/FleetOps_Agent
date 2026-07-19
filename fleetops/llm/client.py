"""The single asynchronous LLM client protocol."""

from typing import Protocol

from fleetops.llm.types import LLMRequest, LLMResponse, ModelCapabilities


class LLMClient(Protocol):
    @property
    def model_id(self) -> str: ...

    @property
    def capabilities(self) -> ModelCapabilities: ...

    async def generate(self, request: LLMRequest) -> LLMResponse: ...

