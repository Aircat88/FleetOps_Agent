"""DeepSeek OpenAI-compatible Chat Completions adapter.

Adapted from internal reference:
design_guidelines/参考代码/hello_agents/core/llm_adapters.py::OpenAIAdapter.
FleetOps changes: one native async path, injected client, fixed model snapshot,
structured safe errors, no provider guessing, and no shared last-call state.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
import time
from typing import Any

from fleetops.llm.errors import (
    LLMCallError,
    LLMErrorCategory,
    LLMErrorInfo,
)
from fleetops.llm.types import (
    FinishReason,
    LLMMessage,
    LLMRequest,
    LLMResponse,
    LLMRole,
    LLMToolCall,
    ModelCapabilities,
    TokenUsage,
)


def _get(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(name, default)
    return getattr(value, name, default)


def _message_to_provider(message: LLMMessage) -> dict[str, Any]:
    result: dict[str, Any] = {"role": message.role.value, "content": message.content}
    if message.role is LLMRole.TOOL:
        result["tool_call_id"] = message.tool_call_id
    if message.tool_calls:
        result["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {
                    "name": call.name,
                    "arguments": call.arguments_json,
                },
            }
            for call in message.tool_calls
        ]
    return result


def _finish_reason(value: Any) -> FinishReason:
    try:
        return FinishReason(str(value))
    except ValueError:
        return FinishReason.UNKNOWN


def _provider_code(exc: Exception) -> str | None:
    direct = getattr(exc, "code", None)
    if direct:
        return str(direct)
    body = getattr(exc, "body", None)
    if isinstance(body, Mapping):
        error = body.get("error", body)
        if isinstance(error, Mapping) and error.get("code"):
            return str(error["code"])
    return None


def _retry_after(exc: Exception) -> float | None:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if headers is None and isinstance(response, Mapping):
        headers = response.get("headers")
    if headers:
        value = headers.get("retry-after") or headers.get("Retry-After")
        if value is not None:
            try:
                parsed = float(value)
                return parsed if parsed >= 0 else None
            except (TypeError, ValueError):
                return None
    return None


def _map_error(exc: Exception) -> LLMCallError:
    status = getattr(exc, "status_code", None)
    response = getattr(exc, "response", None)
    if status is None:
        status = getattr(response, "status_code", None)
    code = _provider_code(exc)
    class_name = type(exc).__name__.lower()

    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)) or "timeout" in class_name:
        category = LLMErrorCategory.TIMEOUT
        retryable = True
    elif "connection" in class_name:
        category = LLMErrorCategory.CONNECTION
        retryable = True
    elif status == 429 and code and "quota" in code.lower():
        category = LLMErrorCategory.QUOTA
        retryable = False
    elif status == 429:
        category = LLMErrorCategory.RATE_LIMIT
        retryable = True
    elif status in (401, 403):
        category = LLMErrorCategory.AUTHENTICATION
        retryable = False
    elif status in (400, 422):
        category = LLMErrorCategory.INVALID_REQUEST
        retryable = False
    elif isinstance(status, int) and status >= 500:
        category = LLMErrorCategory.PROVIDER_ERROR
        retryable = True
    else:
        category = LLMErrorCategory.PROVIDER_ERROR
        retryable = False

    safe_messages = {
        LLMErrorCategory.TIMEOUT: "Model request timed out",
        LLMErrorCategory.CONNECTION: "Model provider connection failed",
        LLMErrorCategory.RATE_LIMIT: "Model provider rate limit exceeded",
        LLMErrorCategory.QUOTA: "Model provider quota exhausted",
        LLMErrorCategory.AUTHENTICATION: "Model provider authentication failed",
        LLMErrorCategory.INVALID_REQUEST: "Model provider rejected the request",
        LLMErrorCategory.PROVIDER_ERROR: "Model provider request failed",
    }
    return LLMCallError(
        LLMErrorInfo(
            category=category,
            safe_message=safe_messages[category],
            retryable=retryable,
            status_code=status if isinstance(status, int) else None,
            provider_code=code,
            retry_after_seconds=_retry_after(exc),
        )
    )


class OpenAICompatibleAdapter:
    def __init__(
        self,
        *,
        client: Any,
        model: str,
        capabilities: ModelCapabilities,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if model != "deepseek-v4-pro":
            raise ValueError("Phase 0 adapter model must be deepseek-v4-pro")
        self._client = client
        self._model = model
        self._capabilities = capabilities
        self._clock = clock

    @property
    def model_id(self) -> str:
        return self._model

    @property
    def capabilities(self) -> ModelCapabilities:
        return self._capabilities

    async def generate(self, request: LLMRequest) -> LLMResponse:
        if request.tools and not self._capabilities.tool_calling:
            raise LLMCallError(
                LLMErrorInfo(
                    category=LLMErrorCategory.INVALID_REQUEST,
                    safe_message="Configured model does not allow tool calling",
                    retryable=False,
                )
            )
        kwargs: dict[str, Any] = {
            "model": self._model,
            "messages": [_message_to_provider(item) for item in request.messages],
            "temperature": request.temperature,
        }
        if request.max_output_tokens is not None:
            kwargs["max_tokens"] = request.max_output_tokens
        if request.tools:
            kwargs["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": spec.name,
                        "description": spec.description,
                        "parameters": spec.input_schema,
                    },
                }
                for spec in request.tools
            ]
            kwargs["tool_choice"] = request.tool_choice

        started = self._clock()
        try:
            response = await self._client.chat.completions.create(**kwargs)
            choices = _get(response, "choices", ())
            if not choices:
                raise LLMCallError(
                    LLMErrorInfo(
                        category=LLMErrorCategory.PROVIDER_ERROR,
                        safe_message="Model provider returned no choices",
                        retryable=False,
                    )
                )
            choice = choices[0]
            message = _get(choice, "message")
            raw_calls = _get(message, "tool_calls", ()) or ()
            tool_calls = tuple(
                LLMToolCall(
                    id=str(_get(call, "id")),
                    name=str(_get(_get(call, "function"), "name")),
                    arguments_json=str(
                        _get(_get(call, "function"), "arguments", "")
                    ),
                )
                for call in raw_calls
            )
            usage = _get(response, "usage")
            input_tokens = int(_get(usage, "prompt_tokens", 0) or 0)
            output_tokens = int(_get(usage, "completion_tokens", 0) or 0)
            total = _get(usage, "total_tokens", None)
            return LLMResponse(
                text=_get(message, "content"),
                tool_calls=tool_calls,
                usage=TokenUsage(
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    total_tokens=int(total) if total is not None else None,
                ),
                finish_reason=_finish_reason(_get(choice, "finish_reason")),
                model=str(_get(response, "model", self._model)),
                latency_ms=max(0, int((self._clock() - started) * 1000)),
                response_id=_get(response, "id"),
            )
        except asyncio.CancelledError:
            raise
        except LLMCallError:
            raise
        except Exception as exc:
            raise _map_error(exc) from exc
