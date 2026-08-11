import asyncio

import pytest
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from fleetops.console.terminal import AsyncConsoleTerminal
from fleetops.console.view_model import (
    CloseConfirmRequested,
    ConsoleUiReducer,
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
