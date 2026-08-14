from __future__ import annotations

from datetime import datetime, timezone

import pytest

from fleetops.llm.collector import LLMStreamProtocolError, collect_stream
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
from fleetops.llm.json_stream import JsonStringFieldProjector


async def events(*values):
    for value in values:
        yield value


@pytest.mark.asyncio
async def test_collector_preserves_unicode_blocks_and_fragmented_tool_json():
    response = await collect_stream(
        events(
            response_start("resp-1", "model-1", datetime.now(timezone.utc)),
            text_start("a"),
            text_delta("a", "Fleet"),
            text_delta("a", "运维"),
            text_end("a"),
            text_start("b"),
            text_delta("b", "完成"),
            text_end("b"),
            tool_input_start("call-1", "fleetops_test"),
            tool_input_delta("call-1", '{"value"'),
            tool_input_delta("call-1", ':"中文"}'),
            tool_input_end("call-1"),
            tool_call("call-1", "fleetops_test", '{"value":"中文"}'),
            response_finish(
                FinishReason.TOOL_CALLS,
                TokenUsage(input_tokens=3, output_tokens=4),
                12,
            ),
        )
    )

    assert response.text == "Fleet运维完成"
    assert response.tool_calls[0].arguments_json == '{"value":"中文"}'
    assert response.usage.total_tokens == 7


@pytest.mark.asyncio
async def test_collector_rejects_orphan_and_unclosed_events():
    with pytest.raises(LLMStreamProtocolError, match="before response_start"):
        await collect_stream(events(text_delta("a", "x")))
    with pytest.raises(LLMStreamProtocolError, match="open content block"):
        await collect_stream(
            events(
                response_start("response-2", "model", datetime.now(timezone.utc)),
                text_start("a"),
                text_delta("a", "x"),
                response_finish(FinishReason.STOP, TokenUsage(), 1),
            )
        )


def test_json_string_field_projector_emits_only_allowed_fragmented_value():
    projector = JsonStringFieldProjector("answer")

    assert projector.feed('{"outcome":"informational","answer":"Hel') == "Hel"
    assert projector.feed('lo \\u4e16') == "lo 世"
    assert projector.feed('\\u754c","secret":"must-not-appear"}') == "界"
    assert projector.feed("ignored") == ""
