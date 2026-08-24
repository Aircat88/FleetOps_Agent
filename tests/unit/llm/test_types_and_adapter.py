from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from fleetops.llm.adapters.openai_compatible import OpenAICompatibleAdapter, _retry_after
from fleetops.llm.errors import LLMCallError, LLMErrorCategory
from fleetops.llm.types import (
    FinishReason,
    LLMMessage,
    LLMRequest,
    LLMResponse,
    LLMRole,
    LLMToolCall,
    LLMToolSpec,
    ModelCapabilities,
    TokenUsage,
)
from fleetops.testing.fake_llm import FakeLLM


def capabilities(tool_calling: bool = True) -> ModelCapabilities:
    return ModelCapabilities(tool_calling, False, False, None)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"role": LLMRole.TOOL, "content": "x"},
        {"role": LLMRole.USER, "content": "x", "tool_call_id": "call-1"},
        {
            "role": LLMRole.USER,
            "content": "x",
            "tool_calls": (LLMToolCall(id="1", name="tool", arguments_json="{}"),),
        },
        {"role": LLMRole.SYSTEM, "content": None},
    ],
)
def test_message_rejects_invalid_role_combinations(kwargs):
    with pytest.raises(ValidationError):
        LLMMessage(**kwargs)


def test_assistant_response_can_contain_text_and_tool_calls():
    call = LLMToolCall(id="1", name="lookup", arguments_json='{"x":1}')
    message = LLMMessage(
        role=LLMRole.ASSISTANT, content="I will inspect it", tool_calls=(call,)
    )
    response = LLMResponse(
        text=message.content,
        tool_calls=message.tool_calls,
        usage=TokenUsage(input_tokens=2, output_tokens=3),
        finish_reason=FinishReason.TOOL_CALLS,
        model="test-model",
        latency_ms=3,
    )
    assert response.text == "I will inspect it"
    assert response.tool_calls == (call,)
    assert response.usage.total_tokens == 5
    assert '{"x":1}' not in repr(call)


@pytest.mark.asyncio
async def test_fake_llm_fails_when_queue_is_exhausted():
    fake = FakeLLM([])
    request = LLMRequest(messages=(LLMMessage(role=LLMRole.USER, content="hi"),))
    with pytest.raises(AssertionError, match="exhausted"):
        await fake.generate(request)


class FakeCompletions:
    def __init__(self, response=None, error: Exception | None = None):
        self.response = response
        self.error = error
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.response


def fake_client(completions: FakeCompletions):
    return SimpleNamespace(chat=SimpleNamespace(completions=completions))


def provider_response():
    function = SimpleNamespace(name="test_status", arguments='{"bad":')
    tool_call = SimpleNamespace(id="call-1", function=function)
    message = SimpleNamespace(
        content="text too",
        reasoning_content="provider-visible reasoning",
        tool_calls=[tool_call],
    )
    choice = SimpleNamespace(message=message, finish_reason="tool_calls")
    usage = SimpleNamespace(prompt_tokens=11, completion_tokens=7, total_tokens=18)
    return SimpleNamespace(
        id="resp-1",
        model="test-model",
        choices=[choice],
        usage=usage,
    )


@pytest.mark.asyncio
async def test_adapter_maps_chat_completions_without_repairing_arguments():
    completions = FakeCompletions(provider_response())
    adapter = OpenAICompatibleAdapter(
        client=fake_client(completions),
        model="test-model",
        capabilities=capabilities(),
        clock=iter([1.0, 1.025]).__next__,
    )
    tool = LLMToolSpec(
        name="test_status",
        description="status",
        input_schema={"type": "object"},
    )
    response = await adapter.generate(
        LLMRequest(
            messages=(LLMMessage(role=LLMRole.USER, content="inspect"),),
            tools=(tool,),
            max_output_tokens=64,
        )
    )
    assert response.text == "text too"
    assert response.reasoning_text == "provider-visible reasoning"
    assert response.tool_calls[0].arguments_json == '{"bad":'
    assert response.usage.total_tokens == 18
    assert response.finish_reason is FinishReason.TOOL_CALLS
    assert response.response_id == "resp-1"
    call = completions.calls[0]
    assert call["model"] == "test-model"
    assert call["stream"] is True
    assert "stream_options" not in call
    assert call["max_tokens"] == 64
    assert call["tool_choice"] == "auto"
    assert call["tools"][0]["function"]["parameters"] == {"type": "object"}
    assert "timestamp" not in call["messages"][0]


@pytest.mark.asyncio
async def test_adapter_omits_max_tokens_when_not_requested():
    response = provider_response()
    response.choices[0].message.tool_calls = []
    response.choices[0].finish_reason = "stop"
    completions = FakeCompletions(response)
    adapter = OpenAICompatibleAdapter(
        client=fake_client(completions),
        model="test-model",
        capabilities=capabilities(),
    )
    await adapter.generate(
        LLMRequest(messages=(LLMMessage(role=LLMRole.USER, content="hi"),))
    )
    assert "max_tokens" not in completions.calls[0]
    assert "tools" not in completions.calls[0]


class ProviderException(Exception):
    def __init__(self, status_code=None, code=None, headers=None):
        super().__init__("secret-provider-body")
        self.status_code = status_code
        self.code = code
        self.response = SimpleNamespace(headers=headers or {})


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"Retry-After": "1.25"}, 1.25),
        ({"retry-after-ms": "250"}, 0.25),
        ({"RETRY-AFTER": "invalid"}, None),
        ({"retry-after": "-2"}, None),
    ],
)
def test_retry_after_parses_numeric_headers_case_insensitively(headers, expected):
    assert _retry_after(ProviderException(429, headers=headers)) == expected


def test_retry_after_http_date_in_past_is_zero():
    past = format_datetime(datetime.now(timezone.utc) - timedelta(minutes=1))
    assert _retry_after(ProviderException(429, headers={"retry-after": past})) == 0.0


@pytest.mark.parametrize(
    ("error", "category", "retryable"),
    [
        (asyncio.TimeoutError(), LLMErrorCategory.TIMEOUT, True),
        (ProviderException(401), LLMErrorCategory.AUTHENTICATION, False),
        (ProviderException(402), LLMErrorCategory.QUOTA, False),
        (ProviderException(429), LLMErrorCategory.RATE_LIMIT, True),
        (ProviderException(429, "insufficient_quota"), LLMErrorCategory.QUOTA, False),
        (ProviderException(400), LLMErrorCategory.INVALID_REQUEST, False),
        (ProviderException(503), LLMErrorCategory.PROVIDER_ERROR, True),
    ],
)
@pytest.mark.asyncio
async def test_adapter_maps_safe_errors(error, category, retryable):
    adapter = OpenAICompatibleAdapter(
        client=fake_client(FakeCompletions(error=error)),
        model="test-model",
        capabilities=capabilities(),
    )
    with pytest.raises(LLMCallError) as caught:
        await adapter.generate(
            LLMRequest(messages=(LLMMessage(role=LLMRole.USER, content="hi"),))
        )
    assert caught.value.info.category is category
    assert caught.value.info.retryable is retryable
    assert "secret-provider-body" not in str(caught.value)


@pytest.mark.asyncio
async def test_adapter_rejects_tools_before_network_when_capability_is_false():
    completions = FakeCompletions(provider_response())
    adapter = OpenAICompatibleAdapter(
        client=fake_client(completions),
        model="test-model",
        capabilities=capabilities(False),
    )
    with pytest.raises(LLMCallError) as caught:
        await adapter.generate(
            LLMRequest(
                messages=(LLMMessage(role=LLMRole.USER, content="hi"),),
                tools=(LLMToolSpec(name="abc", description="", input_schema={}),),
            )
        )
    assert caught.value.info.category is LLMErrorCategory.INVALID_REQUEST
    assert completions.calls == []


@pytest.mark.asyncio
async def test_adapter_propagates_cancelled_error():
    adapter = OpenAICompatibleAdapter(
        client=fake_client(FakeCompletions(error=asyncio.CancelledError())),
        model="test-model",
        capabilities=capabilities(),
    )
    with pytest.raises(asyncio.CancelledError):
        await adapter.generate(
            LLMRequest(messages=(LLMMessage(role=LLMRole.USER, content="hi"),))
        )
