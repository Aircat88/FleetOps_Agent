"""prompt_toolkit integration for asynchronous, redraw-safe console input."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import time

from prompt_toolkit import PromptSession
from prompt_toolkit.application import get_app
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.patch_stdout import patch_stdout


class AsyncConsoleTerminal:
    def __init__(
        self,
        *,
        status: Callable[[], str] | None = None,
        clock: Callable[[], float] = time.monotonic,
        interrupt_window_seconds: float = 5.0,
    ) -> None:
        self._status = status or (lambda: "idle")
        self._clock = clock
        self._window = interrupt_window_seconds
        self._last_escape: float | None = None
        self._cancel: Callable[[], Awaitable[None]] | None = None
        bindings = KeyBindings()

        @bindings.add("escape")
        def escape(_event) -> None:
            now = self._clock()
            if (
                self._last_escape is not None
                and now - self._last_escape <= self._window
            ):
                self._last_escape = None
                if self._cancel is not None:
                    asyncio.create_task(self._cancel())
            else:
                self._last_escape = now
            get_app().invalidate()

        self._session: PromptSession[str] = PromptSession(key_bindings=bindings)

    def set_cancel_handler(
        self, handler: Callable[[], Awaitable[None]]
    ) -> None:
        self._cancel = handler

    def set_status_provider(self, status: Callable[[], str]) -> None:
        self._status = status

    async def prompt(self, message: str) -> str:
        def toolbar() -> str:
            value = self._status()
            if (
                self._last_escape is not None
                and self._clock() - self._last_escape <= self._window
            ):
                return f"{value} | press Esc again to cancel"
            return value

        with patch_stdout(raw=True):
            return await self._session.prompt_async(
                message, bottom_toolbar=toolbar
            )
