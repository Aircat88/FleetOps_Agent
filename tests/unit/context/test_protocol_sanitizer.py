from __future__ import annotations

import pytest

from fleetops.agent_runtime.workflow.node import NodeContext
from fleetops.context.protocol_sanitizer import (
    EMPTY_TOOL_RESULT_CONTENT,
    MISSING_TOOL_RESULT_CONTENT,
    sanitize_tool_protocol,
)
from fleetops.llm.types import (
    FinishReason,
    LLMMessage,
    LLMRequest,
    LLMResponse,
    LLMRole,
    LLMToolCall,
)
from fleetops.testing.fake_llm import FakeLLM
from fleetops.testing.fake_tool import FakeToolInvoker
from tests.conftest import make_context


def corrupted_messages() -> tuple[LLMMessage, ...]:
    valid = LLMToolCall(id="call-1", name="inventory_list", arguments_json="{}")
    malformed = LLMToolCall.model_construct(
        id="call-bad", name="", arguments_json="{}"
    )
    missing = LLMToolCall(id="call-2", name="linux_status", arguments_json="{}")
    return (
        LLMMessage(role=LLMRole.USER, content="inspect"),
        LLMMessage(
            role=LLMRole.ASSISTANT,
            content=None,
            tool_calls=(valid, malformed),
        ),
        LLMMessage(role=LLMRole.TOOL, tool_call_id="orphan", content="secret"),
        LLMMessage(role=LLMRole.TOOL, tool_call_id="call-1", content=""),
        LLMMessage(role=LLMRole.ASSISTANT, content=None, tool_calls=(missing,)),
    )


def test_sanitizer_repairs_tool_protocol_without_mutating_input():
    messages = corrupted_messages()
    original_ids = tuple(id(message) for message in messages)
    original_dump = tuple(message.model_dump() for message in messages)

    result = sanitize_tool_protocol(messages)

    assert tuple(message.role for message in result.messages) == (
        LLMRole.USER,
        LLMRole.ASSISTANT,
        LLMRole.TOOL,
        LLMRole.ASSISTANT,
        LLMRole.TOOL,
    )
    assert result.messages[1].tool_calls[0].id == "call-1"
    assert result.messages[2].content == EMPTY_TOOL_RESULT_CONTENT
    assert result.messages[-1].tool_call_id == "call-2"
    assert result.messages[-1].content == MISSING_TOOL_RESULT_CONTENT
    assert "secret" not in tuple(item.content for item in result.messages)
    assert tuple(id(message) for message in messages) == original_ids
    assert tuple(message.model_dump() for message in messages) == original_dump


@pytest.mark.asyncio
async def test_node_context_sends_repaired_copy_and_emits_observation_event():
    response = LLMResponse(
        text="done",
        finish_reason=FinishReason.STOP,
        model="fake-model",
        latency_ms=1,
    )
    llm = FakeLLM([response])
    run, sink = make_context()
    node = NodeContext(run=run, tools=FakeToolInvoker([]), _llm=llm)
    messages = corrupted_messages()

    await node.call_llm(LLMRequest(messages=messages))

    assert llm.requests[0].messages == sanitize_tool_protocol(messages).messages
    repaired = [event for event in sink.events if event.type.value == "context_protocol_repaired"]
    assert len(repaired) == 1
    assert repaired[0].payload["repair_count"] == 4
    assert messages == corrupted_messages()
