from io import StringIO

from fleetops.devtools.live_agent_harness.cli import (
    LiveTracePrinter,
    ObservedLLM,
    _startup_menu,
    assert_rm_guard,
)
from fleetops.llm.types import (
    FinishReason,
    LLMMessage,
    LLMRequest,
    LLMResponse,
    LLMRole,
    ModelCapabilities,
    TokenUsage,
)
from fleetops.testing.fake_llm import FakeLLM


def final_response(text: str) -> LLMResponse:
    return LLMResponse(
        text=text,
        usage=TokenUsage(input_tokens=1, output_tokens=1, total_tokens=2),
        finish_reason=FinishReason.STOP,
        model="fake-model",
        latency_ms=1,
    )


async def test_observed_llm_prints_request_and_response():
    stream = StringIO()
    trace = LiveTracePrinter(stream, debug=True)
    llm = ObservedLLM(
        FakeLLM(
            [final_response("visible answer")],
            capabilities=ModelCapabilities(True, False, False, None),
        ),
        trace,
    )
    await llm.generate(
        LLMRequest(messages=(LLMMessage(role=LLMRole.USER, content="hello"),))
    )
    output = stream.getvalue()
    assert "LLM REQUEST #1" in output
    assert '"content": "hello"' in output
    assert "LLM RESPONSE #1" in output


def test_startup_menu_toggles_debug_and_can_exit():
    stream = StringIO()
    choices = iter(("2", "1"))
    assert _startup_menu(stream=stream, input_fn=lambda _: next(choices)) is True
    assert "2：调试模式：true" in stream.getvalue()
    assert _startup_menu(stream=StringIO(), input_fn=lambda _: "3") is None


def test_rm_guard_uses_new_dynamic_tool_schema():
    stream = StringIO()
    assert_rm_guard(LiveTracePrinter(stream, debug=True), "gateway-01")
    assert "启动安全自检：PASS" in stream.getvalue()
