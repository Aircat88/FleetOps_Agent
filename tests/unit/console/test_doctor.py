from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from fleetops.console import doctor
from fleetops.llm.errors import LLMCallError, LLMErrorCategory, LLMErrorInfo
from fleetops.llm.events import (
    response_finish,
    response_start,
    text_delta,
    text_end,
    text_start,
    tool_call,
    tool_input_delta,
    tool_input_end,
    tool_input_start,
)
from fleetops.llm.types import FinishReason, TokenUsage


class FakeProbeClient:
    def __init__(self) -> None:
        self.requests = []

    async def stream(self, request):
        self.requests.append(request)
        yield response_start(
            f"response-{len(self.requests)}",
            "deepseek-test",
            datetime.now(timezone.utc),
        )
        if len(self.requests) == 1:
            yield text_start("text-0")
            yield text_delta("text-0", "FleetOps ")
            yield text_delta("text-0", "stream probe")
            yield text_end("text-0")
            yield response_finish(FinishReason.STOP, TokenUsage(), 1)
            return
        yield tool_input_start("call-1", "fleetops_doctor_echo")
        yield tool_input_delta("call-1", '{"value":"probe"}')
        yield tool_input_end("call-1")
        yield tool_call(
            "call-1", "fleetops_doctor_echo", '{"value":"probe"}'
        )
        yield response_finish(FinishReason.TOOL_CALLS, TokenUsage(), 2)


class TransientProbeClient(FakeProbeClient):
    def __init__(self) -> None:
        super().__init__()
        self.attempts = 0

    async def stream(self, request):
        self.attempts += 1
        if self.attempts == 1:
            raise LLMCallError(LLMErrorInfo(
                category=LLMErrorCategory.PROVIDER_ERROR,
                safe_message="temporary failure",
                retryable=True,
                status_code=503,
            ))
        async for event in super().stream(request):
            yield event


@pytest.mark.asyncio
async def test_online_doctor_uses_deepseek_compatible_auto_tool_choice(monkeypatch):
    client = FakeProbeClient()
    monkeypatch.setattr(
        doctor,
        "LLMSettings",
        lambda: SimpleNamespace(timeout_seconds=30.0, model="deepseek-test"),
    )
    monkeypatch.setattr(doctor, "build_llm_client", lambda _settings: client)

    check = await doctor._online_provider_check()

    assert check.status == "ok"
    assert client.requests[0].max_output_tokens == 256
    tool_request = client.requests[1]
    assert tool_request.tool_choice == "auto"
    assert tool_request.max_output_tokens == 256


@pytest.mark.asyncio
async def test_online_doctor_retries_transient_failure_before_stream(monkeypatch):
    client = TransientProbeClient()
    async def no_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(
        doctor,
        "LLMSettings",
        lambda: SimpleNamespace(timeout_seconds=30.0, model="test-model"),
    )
    monkeypatch.setattr(doctor, "build_llm_client", lambda _settings: client)
    monkeypatch.setattr(doctor.asyncio, "sleep", no_sleep)

    check = await doctor._online_provider_check()

    assert check.status == "ok"
    assert client.attempts == 3


@pytest.mark.asyncio
async def test_online_doctor_reports_persistent_503_as_upstream_outage(monkeypatch):
    class UnavailableClient:
        async def stream(self, _request):
            raise LLMCallError(LLMErrorInfo(
                category=LLMErrorCategory.PROVIDER_ERROR,
                safe_message="temporary failure",
                retryable=True,
                status_code=503,
            ))
            yield

    async def no_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(
        doctor,
        "LLMSettings",
        lambda: SimpleNamespace(timeout_seconds=30.0, model="test-model"),
    )
    monkeypatch.setattr(doctor, "build_llm_client", lambda _settings: UnavailableClient())
    monkeypatch.setattr(doctor.asyncio, "sleep", no_sleep)

    check = await doctor._online_provider_check()

    assert check.status == "error"
    assert "status=503" in check.summary
    assert "upstream model pool is temporarily unavailable" in check.fix
