import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.data_structures import Point
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.output.base import Size
from prompt_toolkit.utils import get_cwidth

from fleetops.console.terminal import AsyncConsoleTerminal
from fleetops.console.view_model import (
    AssistantDelta,
    AssistantStarted,
    CloseConfirmRequested,
    ConsoleUiReducer,
    QueueChanged,
    QueuedTurnView,
    ScrollbackEntry,
    ScrollbackEntryKind,
    ReplayItem,
    InteractionRequested,
    ContextTelemetryUpdated,
)
from fleetops.application.services.interaction_service import (
    InteractionKind,
    InteractionRequest,
    InteractionStatus,
)


@pytest.mark.asyncio
async def test_application_submits_unicode_and_keeps_one_runtime():
    with create_pipe_input() as pipe:
        terminal = AsyncConsoleTerminal(input=pipe, output=DummyOutput())
        first = asyncio.create_task(terminal.prompt())
        await asyncio.sleep(0.05)
        pipe.send_text("中文 input\r")
        assert await asyncio.wait_for(first, 1) == "中文 input"

        second = asyncio.create_task(terminal.prompt())
        await asyncio.sleep(0.05)
        pipe.send_text("second\r")
        assert await asyncio.wait_for(second, 1) == "second"
        assert terminal.application.is_running
        await terminal.close()


@pytest.mark.asyncio
async def test_default_close_decision_maps_enter_to_close_command():
    with create_pipe_input() as pipe:
        terminal = AsyncConsoleTerminal(input=pipe, output=DummyOutput())
        state = ConsoleUiReducer().reduce(CloseConfirmRequested("session-1"))
        terminal.render(state)
        prompt = asyncio.create_task(terminal.prompt())
        await asyncio.sleep(0.05)
        pipe.send_text("\r")
        assert await asyncio.wait_for(prompt, 1) == "/close"
        await terminal.close()


@pytest.mark.asyncio
async def test_submission_between_prompt_waiters_is_buffered_not_lost():
    with create_pipe_input() as pipe:
        terminal = AsyncConsoleTerminal(input=pipe, output=DummyOutput())
        first = asyncio.create_task(terminal.prompt())
        await asyncio.sleep(0.05)
        pipe.send_text("first\rsecond\r")

        assert await asyncio.wait_for(first, 1) == "first"
        assert await asyncio.wait_for(terminal.prompt(), 1) == "second"
        await terminal.close()


def test_queue_is_visible_above_composer_and_can_restore_draft():
    terminal = AsyncConsoleTerminal(output=DummyOutput())
    reducer = ConsoleUiReducer()
    state = reducer.reduce(QueueChanged((QueuedTurnView("q-1", "next request"),)))
    terminal.render(state)

    assert "next request" in terminal._queue_text()
    assert "/edit 1" in terminal._queue_text()


def test_unknown_context_window_is_omitted_from_footer():
    terminal = AsyncConsoleTerminal(output=DummyOutput())
    state = ConsoleUiReducer().reduce(ContextTelemetryUpdated(
        llm_call_index=1, estimated_input_tokens=1234,
        usable_input_tokens=None, context_window_tokens=None,
    ))
    terminal.render(state)

    footer = "".join(fragment[1] for fragment in terminal._status_text())
    assert "unavailable" not in footer
    assert "context" not in footer


def test_footer_degrades_across_wide_medium_and_narrow_widths(monkeypatch):
    output = DummyOutput()
    terminal = AsyncConsoleTerminal(output=output)
    reducer = ConsoleUiReducer()
    state = reducer.reduce(ContextTelemetryUpdated(
        llm_call_index=1, estimated_input_tokens=33_000,
        usable_input_tokens=100_000, context_window_tokens=128_000,
    ))
    terminal.render(state)

    monkeypatch.setattr(output, "get_size", lambda: Size(rows=24, columns=120))
    wide = "".join(fragment[1] for fragment in terminal._status_text())
    monkeypatch.setattr(output, "get_size", lambda: Size(rows=24, columns=80))
    medium = "".join(fragment[1] for fragment in terminal._status_text())
    monkeypatch.setattr(output, "get_size", lambda: Size(rows=24, columns=50))
    narrow = "".join(fragment[1] for fragment in terminal._status_text())

    assert "context ~33,000/100,000 33%" in wide
    assert "approval_required" in wide
    assert "context 33%" in medium and "fake" not in medium
    assert "context" not in narrow
    assert all(get_cwidth(value) <= width for value, width in (
        (wide, 120), (medium, 80), (narrow, 50),
    ))


def test_resize_keeps_same_anchor_entry_visible():
    terminal = AsyncConsoleTerminal(output=DummyOutput())
    reducer = ConsoleUiReducer()
    for index in range(40):
        state = reducer.reduce(ReplayItem(ScrollbackEntry(
            entry_id=f"entry-{index}", kind=ScrollbackEntryKind.ASSISTANT,
            content=(f"entry {index} " + "wrapped content " * 8),
        )))
    terminal._entries.sync(state, width=120)
    terminal._body.refresh(width=120, changed=())
    terminal._body.create_content(120, 12)
    terminal._viewport.scroll(terminal._body.lines, -30)
    anchor_id = terminal._viewport._anchor[0]

    terminal._body.create_content(72, 12)

    assert terminal._viewport._anchor is not None
    assert terminal._viewport._anchor[0] == anchor_id
    assert any(entry_id == anchor_id for entry_id, _, _ in terminal._body.lines)


def test_retained_entries_keep_semantic_identity_and_status_styles():
    terminal = AsyncConsoleTerminal(output=DummyOutput())
    reducer = ConsoleUiReducer()
    state = reducer.reduce(ReplayItem(ScrollbackEntry(
        entry_id="user-1", kind=ScrollbackEntryKind.USER, content="hello",
    )))
    state = reducer.reduce(ReplayItem(ScrollbackEntry(
        entry_id="assistant-1", kind=ScrollbackEntryKind.ASSISTANT,
        content="response",
    )))
    terminal.render(state)

    lines = terminal._body.lines
    styles = {
        "".join(fragment[1] for fragment in line): line[0][0]
        for _, _, line in lines if line
    }
    assert styles["YOU"] == "class:accent"
    assert styles["FLEET"] == "class:accent"


def test_each_assistant_delta_updates_retained_visible_content():
    terminal = AsyncConsoleTerminal(output=DummyOutput())
    reducer = ConsoleUiReducer()
    terminal.render(reducer.reduce(AssistantStarted("run-1")))

    snapshots = []
    for value in ("Hel", "lo ", "world"):
        terminal.render(reducer.reduce(AssistantDelta("run-1", "block-1", value)))
        snapshots.append("\n".join(
            "".join(fragment[1] for fragment in line)
            for _, _, line in terminal._body.lines
        ))

    assert snapshots[0].endswith("  Hel\n")
    assert snapshots[1].endswith("  Hello\n")
    assert snapshots[2].endswith("  Hello world\n")
    assert terminal._entries.active_layout_rebuilds == 4


def test_scrollback_cursor_can_leave_tail_and_return():
    terminal = AsyncConsoleTerminal(output=DummyOutput())
    reducer = ConsoleUiReducer()
    state = reducer.reduce(ReplayItem(ScrollbackEntry(
        entry_id="long",
        kind=ScrollbackEntryKind.ASSISTANT,
        content="\n".join(f"line {index}" for index in range(80)),
    )))
    terminal.render(state)
    terminal._body_text()

    tail = terminal._body_cursor_position().y
    terminal._scroll_body(-5)
    assert terminal._body_cursor_position().y == tail - 5
    terminal._scroll_body(10_000)
    assert terminal._body_cursor_position().y == tail
    assert terminal._follow_tail is True


def test_streaming_output_is_buffered_while_scrolled_away_from_tail():
    terminal = AsyncConsoleTerminal(output=DummyOutput())
    reducer = ConsoleUiReducer()
    state = reducer.reduce(ReplayItem(ScrollbackEntry(
        entry_id="long",
        kind=ScrollbackEntryKind.ASSISTANT,
        content="\n".join(f"line {index}" for index in range(80)),
    )))
    terminal.render(state)
    before = "".join(fragment[1] for fragment in terminal._body_text())
    terminal._scroll_body(-5)

    reducer.reduce(AssistantStarted("run-1"))
    updated = reducer.reduce(AssistantDelta(
        "run-1", "block-1", "# Heading\nnew streamed content"
    ))
    terminal.render(updated)

    frozen = "".join(fragment[1] for fragment in terminal._body_text())
    assert frozen == before
    assert terminal._new_output is True

    terminal._scroll_body(10_000)
    latest = "".join(fragment[1] for fragment in terminal._body_text())
    assert "new streamed content" in latest
    assert terminal._follow_tail is True
    assert terminal._new_output is False


def test_retained_viewport_keeps_anchor_during_many_stream_deltas():
    terminal = AsyncConsoleTerminal(output=DummyOutput())
    reducer = ConsoleUiReducer()
    for index in range(500):
        state = reducer.reduce(ReplayItem(ScrollbackEntry(
            entry_id=f"entry-{index}", kind=ScrollbackEntryKind.ASSISTANT,
            content=f"committed entry {index}",
        )))
    terminal.render(state)
    terminal._scroll_body(-100)
    anchor = terminal._viewport._anchor
    reducer.reduce(AssistantStarted("run-1"))
    for _ in range(1000):
        state = reducer.reduce(AssistantDelta("run-1", "block-1", "x"))
    terminal.render(state)

    assert terminal._viewport._anchor == anchor
    assert terminal._viewport.unseen_entry_count == 1
    assert terminal._entries.static_layout_rebuilds == 500
    terminal._scroll_body(10**9)
    assert terminal._viewport.unseen_entry_count == 0


@pytest.mark.asyncio
async def test_decision_shows_controls_and_mouse_click_submits_once():
    terminal = AsyncConsoleTerminal(output=DummyOutput())
    state = ConsoleUiReducer().reduce(CloseConfirmRequested("session-1"))
    terminal.render(state)

    fragments = terminal._body_text()
    visible = "".join(fragment[1] for fragment in fragments)
    assert "←/→ or Tab select" in visible
    close_fragment = next(
        fragment for fragment in fragments if fragment[1].startswith("[Close]")
    )
    handler = close_fragment[2]
    event = MouseEvent(
        position=Point(x=0, y=0),
        event_type=MouseEventType.MOUSE_UP,
        button=MouseButton.LEFT,
        modifiers=frozenset(),
    )
    handler(event)
    handler(event)

    assert await terminal._submitted.get() == "/close"
    assert terminal._submitted.empty()


def test_approval_decision_exposes_all_three_phase6_choices():
    now = datetime.now(timezone.utc)
    request = InteractionRequest(
        interaction_id="interaction-1",
        interaction_version="interaction-v1",
        kind=InteractionKind.APPROVAL,
        status=InteractionStatus.PENDING,
        session_id="session-1",
        root_user_message_id="root-1",
        source_run_id="run-1",
        source_call_id="call-1",
        prepared_action_id="action-1",
        prepared_action_hash="a" * 64,
        requested_actor_id="actor-1",
        response_schema={
            "type": "object",
            "properties": {
                "decision": {
                    "enum": ["approve_once", "approve_for_session", "reject"]
                }
            },
        },
        safe_payload={"preview": {"summary": "Make the exact change"}},
        created_at=now,
        expires_at=now + timedelta(minutes=10),
        decided_at=None,
        decided_by=None,
        response=None,
        record_revision=1,
    )
    terminal = AsyncConsoleTerminal(output=DummyOutput())
    terminal.render(ConsoleUiReducer().reduce(InteractionRequested(request)))

    visible = "".join(fragment[1] for fragment in terminal._body_text())
    assert "Approve once" in visible
    assert "Approve for session" in visible
    assert "Reject" in visible


def test_user_input_interaction_does_not_render_approval_choices():
    now = datetime.now(timezone.utc)
    request = InteractionRequest(
        interaction_id="interaction-input",
        interaction_version="interaction-v1",
        kind=InteractionKind.USER_INPUT,
        status=InteractionStatus.PENDING,
        session_id="session-1",
        root_user_message_id="root-1",
        source_run_id="run-1",
        source_call_id="call-1",
        prepared_action_id=None,
        prepared_action_hash=None,
        requested_actor_id="actor-1",
        response_schema={"type": "object"},
        safe_payload={"prompt": "Which service?"},
        created_at=now,
        expires_at=now + timedelta(minutes=10),
        decided_at=None,
        decided_by=None,
        response=None,
        record_revision=1,
    )
    terminal = AsyncConsoleTerminal(output=DummyOutput())
    terminal.render(ConsoleUiReducer().reduce(InteractionRequested(request)))

    visible = "".join(fragment[1] for fragment in terminal._body_text())
    assert "Which service?" in visible
    assert "Approve once" not in visible
