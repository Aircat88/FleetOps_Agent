from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import pytest

from fleetops.context.token_counter import HeuristicTokenEstimator
from fleetops.context.working_summary import (
    SessionWorkingSummary,
    SessionWorkingSummaryScheduler,
    WorkingSummarySettings,
    default_working_summary,
)


@dataclass(frozen=True)
class _Message:
    message_id: str
    content: str
    role: str
    kind: str
    protocol: dict[str, object]


class _Store:
    summary: SessionWorkingSummary | None = None
    lease_owner: str | None = None

    async def get_working_summary(self, session_id: str):
        return self.summary if self.summary and self.summary.session_id == session_id else None

    async def save_working_summary(self, summary: SessionWorkingSummary, *, expected_revision: int):
        current = self.summary
        if current is None:
            if expected_revision != 0:
                return False
        elif current.revision != expected_revision:
            return False
        self.summary = summary
        self.lease_owner = None
        return True

    async def acquire_working_summary_lease(self, session_id: str, *, owner: str, now: datetime, lease_seconds: float):
        del session_id, now, lease_seconds
        if self.lease_owner is not None:
            return False
        self.lease_owner = owner
        return True

    async def release_working_summary_lease(self, session_id: str, *, owner: str):
        del session_id
        if self.lease_owner == owner:
            self.lease_owner = None


def _messages() -> tuple[_Message, ...]:
    return (
        _Message("m-1", "user request " * 10, "user", "text", {}),
        _Message("m-2", "completed response " * 10, "assistant", "text", {}),
    )


@pytest.mark.asyncio
async def test_scheduler_persists_only_a_valid_summary_and_advances_safe_boundary():
    store = _Store()
    scheduler = SessionWorkingSummaryScheduler(
        store, HeuristicTokenEstimator(),
        settings=WorkingSummarySettings(
            start_tokens=1, update_delta_tokens=1, minimum_tool_calls=0,
            output_tokens=128, input_tokens=1024,
        ),
    )
    expected = default_working_summary("s-1").content.replace(
        "- (none)", "- current", 1
    )

    assert await scheduler.schedule(
        "s-1", _messages(), summarize=lambda _prompt, _tokens: _value(expected)
    )
    await scheduler.cancel_and_drain()

    assert store.summary is not None
    assert store.summary.revision == 2
    assert store.summary.last_summarized_message_id == "m-2"
    assert store.summary.tokens_at_last_success > 0


@pytest.mark.asyncio
async def test_scheduler_retains_cursor_when_model_output_is_not_the_fixed_structure():
    store = _Store()
    scheduler = SessionWorkingSummaryScheduler(
        store, HeuristicTokenEstimator(),
        settings=WorkingSummarySettings(
            start_tokens=1, update_delta_tokens=1, minimum_tool_calls=0,
            output_tokens=128, input_tokens=1024,
        ),
    )

    assert await scheduler.schedule(
        "s-1", _messages(), summarize=lambda _prompt, _tokens: _value("not a summary")
    )
    await scheduler.cancel_and_drain()

    assert store.summary == default_working_summary("s-1")


async def _value(value: str) -> str:
    return value
