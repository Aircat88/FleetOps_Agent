"""OpenAI-compatible Chat Completions adapter.

Adapted from internal reference:
design_guidelines/参考代码/hello_agents/core/llm_adapters.py::OpenAIAdapter.
FleetOps changes: one native async path, injected client, fixed model snapshot,
structured safe errors, no provider guessing, and no shared last-call state.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable, Mapping
from contextlib import suppress
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import re
import time
import inspect
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

from fleetops.llm.errors import (
    LLMCallError,
    LLMErrorCategory,
    LLMErrorInfo,
)
from fleetops.llm.collector import collect_stream
from fleetops.llm.events import (
    LLMStreamEvent,
    reasoning_delta,
    reasoning_end,
    reasoning_start,
    response_finish,
    response_start,
    text_delta,
    text_end,
    text_start,
    tool_call,
    tool_input_delta,
    tool_input_end,
    tool_input_start,
    usage_event,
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
from fleetops.infrastructure.attachments.resolver import (
    AttachmentResolver,
    PreparedAttachment,
    wrap_untrusted_text,
)


def _get(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(name, default)
    return getattr(value, name, default)


def _message_to_provider(
    message: LLMMessage,
    *,
    lowered_parts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    content: Any = message.content
    if lowered_parts is not None:
        content = lowered_parts
    elif message.parts and any(getattr(part, "type", None) == "media" for part in message.parts):
        raise ValueError("attachment_materialization_required")
    elif message.parts:
        content = (
            [{"type": "text", "text": part.text} for part in message.parts]
            if message.content is None
            else "".join(part.text for part in message.parts if getattr(part, "type", None) == "text")
        )
    result: dict[str, Any] = {"role": message.role.value, "content": content}
    if message.role is LLMRole.ASSISTANT and message.reasoning_content:
        result["reasoning_content"] = message.reasoning_content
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
    if not headers:
        return None

    def header_value(name: str) -> Any:
        if hasattr(headers, "get"):
            value = headers.get(name) or headers.get(name.title())
            if value is not None:
                return value
        if isinstance(headers, Mapping):
            for key, value in headers.items():
                if isinstance(key, str) and key.lower() == name.lower():
                    return value
        return None

    with suppress(TypeError, ValueError):
        retry_ms = header_value("retry-after-ms")
        if retry_ms is not None:
            seconds = float(retry_ms) / 1000.0
            return seconds if seconds >= 0 else None

    retry_after = header_value("retry-after")
    if retry_after is None:
        return None
    text = str(retry_after).strip()
    if not text:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return float(text)
    try:
        retry_at = parsedate_to_datetime(text)
    except (TypeError, ValueError, OverflowError):
        return None
    if retry_at.tzinfo is None:
        retry_at = retry_at.replace(tzinfo=timezone.utc)
    remaining = (retry_at - datetime.now(retry_at.tzinfo)).total_seconds()
    return max(0.0, remaining)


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
    elif status == 402 or (status == 429 and code and "quota" in code.lower()):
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
        profile_id: str | None = None,
        capabilities: ModelCapabilities,
        clock: Callable[[], float] = time.monotonic,
        attachment_resolver: AttachmentResolver | None = None,
    ) -> None:
        if not model.strip():
            raise ValueError("model must not be empty")
        self._client = client
        self._model = model
        self._profile_id = profile_id or model
        self._capabilities = capabilities
        self._clock = clock
        self._attachment_resolver = attachment_resolver

    @property
    def model_id(self) -> str:
        return self._profile_id

    @property
    def capabilities(self) -> ModelCapabilities:
        return self._capabilities

    def configure_attachment_resolver(self, resolver: AttachmentResolver) -> None:
        """Bind the application-owned managed store after bootstrap assembly."""
        self._attachment_resolver = resolver

    def _request_kwargs(
        self, request: LLMRequest, *, provider_messages: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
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
            "messages": provider_messages if provider_messages is not None else [_message_to_provider(item) for item in request.messages],
            "temperature": request.temperature,
            "stream": True,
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

        return kwargs

    async def lower_prepared_attachment(
        self, item: PreparedAttachment, capabilities: ModelCapabilities | None = None
    ) -> dict[str, Any]:
        """Lower one prepared attachment without exposing a managed path."""
        caps = capabilities or self._capabilities
        if item.kind == "reject" or item.failure_code:
            raise ValueError(item.failure_code or "attachment_unsupported")
        if self._attachment_resolver is None:
            raise ValueError("attachment_materializer_unconfigured")
        if item.kind == "text_extract":
            return {"type": "text", "text": wrap_untrusted_text(item)}
        raw = await self._attachment_resolver.materialize(item)
        if item.kind == "provider_file":
            files_api = getattr(self._client, "files", None)
            create = getattr(files_api, "create", None)
            if create is not None:
                uploaded = create(file=(item.filename, raw), purpose="assistants")
                if inspect.isawaitable(uploaded):
                    uploaded = await uploaded
                file_id = _get(uploaded, "id")
                if file_id:
                    return {"type": "file", "file": {"file_id": str(file_id)}}
        encoded = base64.b64encode(raw).decode("ascii")
        data_url = f"data:{item.media_type};base64,{encoded}"
        if item.media_type.startswith("image/"):
            return {"type": "image_url", "image_url": {"url": data_url}}
        # OpenAI-compatible providers that support files generally accept the
        # ``file_data`` shape.  The adapter intentionally never sends a path.
        return {
            "type": "file",
            "file": {"filename": item.filename, "file_data": data_url},
        }

    async def _request_kwargs_async(self, request: LLMRequest) -> dict[str, Any]:
        if not any(
            any(getattr(part, "type", None) == "media" for part in message.parts)
            for message in request.messages
        ):
            return self._request_kwargs(request)
        if self._attachment_resolver is None:
            raise LLMCallError(LLMErrorInfo(
                category=LLMErrorCategory.INVALID_REQUEST,
                safe_message="Attachment materializer is not configured", retryable=False,
                provider_code="attachment_materializer_unconfigured",
            ))
        lowered_messages: list[dict[str, Any]] = []
        for message in request.messages:
            lowered: list[dict[str, Any]] = []
            for part in message.parts:
                if getattr(part, "type", None) == "text":
                    lowered.append({"type": "text", "text": part.text})
                else:
                    try:
                        prepared = await self._attachment_resolver.prepare_parts(
                            (part,), self._capabilities
                        )
                        lowered.append(await self.lower_prepared_attachment(prepared[0], self._capabilities))
                    except Exception as exc:
                        if isinstance(exc, LLMCallError):
                            raise
                        raise LLMCallError(LLMErrorInfo(
                            category=LLMErrorCategory.INVALID_REQUEST,
                            safe_message="Attachment could not be prepared",
                            retryable=False, provider_code=str(exc) or "attachment_preparation_failed",
                        )) from exc
            value = _message_to_provider(message, lowered_parts=lowered)
            lowered_messages.append(value)
        return self._request_kwargs(request, provider_messages=lowered_messages)

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMStreamEvent]:
        kwargs = await self._request_kwargs_async(request)
        started_clock = self._clock()
        started_at = datetime.now(timezone.utc)
        provider_stream = None
        try:
            provider_stream = await self._client.chat.completions.create(**kwargs)
            if not hasattr(provider_stream, "__aiter__"):
                for event in self._events_from_full_response(
                    provider_stream, started_at, started_clock
                ):
                    yield event
                return

            emitted_start = False
            response_id = f"resp-{uuid4().hex}"
            text_open = False
            reasoning_open = False
            finish_reason = FinishReason.UNKNOWN
            usage = TokenUsage()
            tools: dict[int, dict[str, Any]] = {}
            async for chunk in provider_stream:
                if not emitted_start:
                    yield response_start(
                        str(_get(chunk, "id", response_id) or response_id),
                        str(_get(chunk, "model", self._model)),
                        started_at,
                    )
                    emitted_start = True
                raw_usage = _get(chunk, "usage")
                if raw_usage is not None:
                    usage = _token_usage(raw_usage)
                for choice in _get(chunk, "choices", ()) or ():
                    delta = _get(choice, "delta")
                    content = _get(delta, "content")
                    if isinstance(content, str) and content:
                        if not text_open:
                            yield text_start("text-0")
                            text_open = True
                        yield text_delta("text-0", content)
                    reasoning = _get(delta, "reasoning_content")
                    if isinstance(reasoning, str) and reasoning:
                        if not reasoning_open:
                            yield reasoning_start("reasoning-0")
                            reasoning_open = True
                        yield reasoning_delta("reasoning-0", reasoning)
                    for raw_call in _get(delta, "tool_calls", ()) or ():
                        index = int(_get(raw_call, "index", 0) or 0)
                        state = tools.setdefault(
                            index,
                            {"id": None, "name": "", "arguments": [], "started": False},
                        )
                        call_id = _get(raw_call, "id")
                        if call_id:
                            state["id"] = str(call_id)
                        function = _get(raw_call, "function")
                        name_part = _get(function, "name")
                        if name_part:
                            state["name"] += str(name_part)
                        arguments = _get(function, "arguments")
                        if arguments:
                            if not state["started"]:
                                state["id"] = state["id"] or f"call-{index}"
                                if not state["name"]:
                                    raise ValueError("tool arguments arrived before tool name")
                                yield tool_input_start(state["id"], state["name"])
                                state["started"] = True
                            state["arguments"].append(str(arguments))
                            yield tool_input_delta(state["id"], str(arguments))
                    raw_finish = _get(choice, "finish_reason")
                    if raw_finish is not None:
                        finish_reason = _finish_reason(raw_finish)
            if not emitted_start:
                raise LLMCallError(
                    LLMErrorInfo(
                        category=LLMErrorCategory.PROVIDER_ERROR,
                        safe_message="Model provider returned no stream events",
                        retryable=False,
                    )
                )
            if text_open:
                yield text_end("text-0")
            if reasoning_open:
                yield reasoning_end("reasoning-0")
            for index in sorted(tools):
                state = tools[index]
                call_id = state["id"] or f"call-{index}"
                name = state["name"]
                if not name:
                    raise ValueError("tool call ended without a name")
                if not state["started"]:
                    yield tool_input_start(call_id, name)
                arguments_json = "".join(state["arguments"])
                yield tool_input_end(call_id)
                yield tool_call(call_id, name, arguments_json)
            yield usage_event(usage)
            yield response_finish(
                finish_reason,
                usage,
                max(0, int((self._clock() - started_clock) * 1000)),
            )
        except asyncio.CancelledError:
            raise
        except LLMCallError:
            raise
        except Exception as exc:
            raise _map_error(exc) from exc
        finally:
            close = getattr(provider_stream, "aclose", None)
            if close is not None:
                await close()

    async def generate(self, request: LLMRequest) -> LLMResponse:
        return await collect_stream(self.stream(request))

    def _events_from_full_response(
        self, response: Any, started_at: datetime, started_clock: float
    ) -> tuple[LLMStreamEvent, ...]:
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
        events = [
            response_start(
                str(_get(response, "id") or f"resp-{uuid4().hex}"),
                str(_get(response, "model", self._model)),
                started_at,
            )
        ]
        content = _get(message, "content")
        if isinstance(content, str) and content:
            events.extend((text_start("text-0"), text_delta("text-0", content), text_end("text-0")))
        reasoning = _get(message, "reasoning_content")
        if isinstance(reasoning, str) and reasoning:
            events.extend((reasoning_start("reasoning-0"), reasoning_delta("reasoning-0", reasoning), reasoning_end("reasoning-0")))
        for index, raw_call in enumerate(_get(message, "tool_calls", ()) or ()):
            function = _get(raw_call, "function")
            call_id = str(_get(raw_call, "id", f"call-{index}"))
            name = str(_get(function, "name"))
            arguments = str(_get(function, "arguments", ""))
            events.append(tool_input_start(call_id, name))
            if arguments:
                events.append(tool_input_delta(call_id, arguments))
            events.extend((tool_input_end(call_id), tool_call(call_id, name, arguments)))
        usage = _token_usage(_get(response, "usage"))
        events.append(usage_event(usage))
        events.append(
            response_finish(
                _finish_reason(_get(choice, "finish_reason")),
                usage,
                max(0, int((self._clock() - started_clock) * 1000)),
            )
        )
        return tuple(events)


def _token_usage(value: Any) -> TokenUsage:
    input_tokens = int(_get(value, "prompt_tokens", 0) or 0)
    output_tokens = int(_get(value, "completion_tokens", 0) or 0)
    prompt_details = _get(value, "prompt_tokens_details")
    cached_tokens = int(_get(prompt_details, "cached_tokens", 0) or 0)
    total = _get(value, "total_tokens", None)
    return TokenUsage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_tokens=cached_tokens,
        total_tokens=int(total) if total is not None else None,
        reported=value is not None,
    )
