"""Scripted LLM fake that fails when unexpected calls are made."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Iterable

from fleetops.llm.types import (
    LLMRequest,
    LLMResponse,
    ModelCapabilities,
)


class FakeLLM:
    def __init__(
        self,
        responses: Iterable[LLMResponse | Exception],
        *,
        model_id: str = "fake-model",
        capabilities: ModelCapabilities | None = None,
        gate: asyncio.Event | None = None,
    ) -> None:
        self._responses = deque(responses)
        self._model_id = model_id
        self._capabilities = capabilities or ModelCapabilities(
            tool_calling=False,
            provider_structured_output=False,
            streaming=False,
            context_window_tokens=None,
        )
        self._gate = gate
        self.requests: list[LLMRequest] = []

    @property
    def model_id(self) -> str:
        return self._model_id

    @property
    def capabilities(self) -> ModelCapabilities:
        return self._capabilities

    async def generate(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        if self._gate is not None:
            await self._gate.wait()
        if not self._responses:
            raise AssertionError("FakeLLM response queue exhausted")
        item = self._responses.popleft()
        if isinstance(item, Exception):
            raise item
        return item

