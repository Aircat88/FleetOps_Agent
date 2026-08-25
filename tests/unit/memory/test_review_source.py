from __future__ import annotations

from datetime import datetime, timezone

import pytest

from fleetops.agents.fleetops.session_store import MessageKind, MessageRecord, MessageRole
from fleetops.infrastructure.session.memory_review_source import SessionMemoryReviewSource


class _Sessions:
    def __init__(self, messages: tuple[MessageRecord, ...], summary: object | None = None) -> None:
        self._messages = messages
        self._summary = summary

    async def list_messages(self, _session_id: str) -> tuple[MessageRecord, ...]:
        return self._messages

    async def get_working_summary(self, _session_id: str):
        return self._summary


def _message(message_id: str, content: str) -> MessageRecord:
    return MessageRecord(
        message_id, "session", "run", 1, MessageRole.USER, MessageKind.TEXT,
        content, {}, None, None, None, datetime.now(timezone.utc),
    )


@pytest.mark.asyncio
async def test_review_source_respects_cursor_and_single_message_budget() -> None:
    source = SessionMemoryReviewSource(_Sessions((
        _message("m1", "already reviewed"), _message("m2", "x" * 500),
    )))

    window = await source.read_window(
        session_id="session", after_cursor="m1", window_end="m2", max_bytes=80,
    )

    assert len(window.material.encode("utf-8")) <= 80
    assert "already reviewed" not in window.material
    assert window.end_cursor == "m2"


@pytest.mark.asyncio
async def test_review_source_adds_bounded_derived_context_without_granting_it_as_source() -> None:
    compaction = MessageRecord(
        "summary-1", "session", "run", 1, MessageRole.SYSTEM, MessageKind.COMPACTION,
        "Previous compacted discussion.", {}, None, None, None, datetime.now(timezone.utc),
    )
    tool_call = MessageRecord(
        "tool-call-1", "session", "run", 2, MessageRole.ASSISTANT, MessageKind.TOOL_CALLS,
        "", {"tool_calls": [{"name": "search_memory"}]}, None, None, None, datetime.now(timezone.utc),
    )
    summary = type("Summary", (), {"content": "Current work is to finish review."})()
    source = SessionMemoryReviewSource(_Sessions((compaction, tool_call, _message("m1", "durable decision")), summary))

    window = await source.read_window(
        session_id="session", after_cursor=None, window_end="m1", max_bytes=1024,
    )

    assert "session working summary" in window.material
    assert "latest compaction summary" in window.material
    assert "search_memory" in window.material
    assert [item.citation for item in window.sources] == ["session-message:m1"]
