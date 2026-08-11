import asyncio

import pytest
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.data_structures import Point
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType
from prompt_toolkit.output import DummyOutput

from fleetops.console.terminal import AsyncConsoleTerminal
from fleetops.console.view_model import (
    CloseConfirmRequested,
    ConsoleUiReducer,
    QueueChanged,
    QueuedTurnView,
    ScrollbackEntry,
    ScrollbackEntryKind,
    ReplayItem,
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
