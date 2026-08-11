"""One prompt_toolkit Application that owns the interactive terminal."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from pathlib import Path
import time

from prompt_toolkit.application import Application
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import (
    BufferControl,
    ConditionalContainer,
    FormattedTextControl,
    HSplit,
    Layout,
    Window,
)
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.styles import Style

from fleetops.console.commands import CommandRegistry, DEFAULT_COMMAND_REGISTRY
from fleetops.console.renderers import render_state_plain
from fleetops.console.theme import ConsoleTheme, select_theme, width_policy
from fleetops.console.view_model import ConsoleViewState, DecisionKind
from fleetops.security.redaction import SecretRedactor


class ConsoleCompleter(Completer):
    def __init__(
        self,
        registry: CommandRegistry,
        workspace_provider: Callable[[], str],
    ) -> None:
        self._registry = registry
        self._workspace = workspace_provider

    def get_completions(
        self, document: Document, complete_event
    ) -> Iterable[Completion]:
        before = document.text_before_cursor
        stripped = before.lstrip()
        if stripped.startswith("/") and " " not in stripped:
            for spec in self._registry.completion_items(stripped):
                yield Completion(
                    f"/{spec.name}",
                    start_position=-len(stripped),
                    display=f"/{spec.name}  {spec.usage}",
                    display_meta=spec.description,
                )
            return
        token = before.rsplit(maxsplit=1)[-1] if before else ""
        if not token.startswith("@"):
            return
        root_text = self._workspace()
        if not root_text:
            return
        root = Path(root_text)
        if not root.is_dir():
            return
        prefix = token[1:].replace("\\", "/").casefold()
        ignored = {".git", ".venv", "__pycache__"}
        count = 0
        try:
            paths = root.rglob("*")
            for path in paths:
                if count >= 100:
                    break
                if not path.is_file() or ignored.intersection(path.parts):
                    continue
                relative = path.relative_to(root).as_posix()
                if prefix and prefix not in relative.casefold():
                    continue
                count += 1
                yield Completion(
                    f"@{relative}", start_position=-len(token), display=relative,
                )
        except OSError:
            return


class AsyncConsoleTerminal:
    """Retained Console surface with a fixed composer and status line."""

    def __init__(
        self,
        *,
        status: Callable[[], str] | None = None,
        workspace: Callable[[], str] | None = None,
        registry: CommandRegistry = DEFAULT_COMMAND_REGISTRY,
        clock: Callable[[], float] = time.monotonic,
        interrupt_window_seconds: float = 5.0,
        input=None,
        output=None,
        redactor: SecretRedactor | None = None,
        theme: ConsoleTheme | None = None,
    ) -> None:
        self._status_provider = status
        self._workspace = workspace or (lambda: self._state.session.workspace)
        self._clock = clock
        self._window = interrupt_window_seconds
        self._last_escape: float | None = None
        self._last_interrupt: float | None = None
        self._cancel: Callable[[], Awaitable[None]] | None = None
        self._state = ConsoleViewState()
        self._redactor = redactor or SecretRedactor()
        self._theme = theme or select_theme()
        self._pending_prompt: asyncio.Future[str] | None = None
        self._run_task: asyncio.Task[object] | None = None
        self._decision_index = 0
        self._follow_tail = True
        self._new_output = False

        self._history = InMemoryHistory()
        self._buffer = Buffer(
            multiline=True,
            history=self._history,
            completer=ConsoleCompleter(registry, self._workspace),
            complete_while_typing=True,
        )
        self._bindings = self._create_bindings()
        self._body = FormattedTextControl(self._body_text, focusable=False)
        self._status = FormattedTextControl(self._status_text, focusable=False)
        composer = Window(
            BufferControl(buffer=self._buffer),
            height=Dimension(min=1, max=6),
            wrap_lines=True,
            dont_extend_height=True,
        )
        self._body_window = Window(
            self._body, wrap_lines=True, always_hide_cursor=True,
        )
        root = HSplit(
            (
                self._body_window,
                Window(height=1, char="─"),
                ConditionalContainer(
                    composer,
                    filter=Condition(lambda: (
                        self._state.decision is None
                        or self._state.decision.kind is DecisionKind.USER_INPUT
                    )),
                ),
                Window(self._status, height=1),
            )
        )
        self.application: Application[object] = Application(
            layout=Layout(root, focused_element=composer),
            key_bindings=self._bindings,
            full_screen=True,
            mouse_support=False,
            input=input,
            output=output,
            style=self._style(),
        )

    def _style(self) -> Style:
        theme = self._theme
        if not theme.color:
            return Style.from_dict({name: "" for name in (
                "", "muted", "accent", "success", "warning", "error", "status",
            )})
        return Style.from_dict({
            "": theme.text,
            "muted": theme.muted,
            "accent": f"bold {theme.accent}".strip(),
            "success": theme.success,
            "warning": theme.warning,
            "error": f"bold {theme.error}".strip(),
            "status": f"bg:{theme.surface} {theme.muted}".strip(),
        })

    def _create_bindings(self) -> KeyBindings:
        bindings = KeyBindings()

        @bindings.add("enter")
        def submit(event) -> None:
            if self._state.decision is not None and self._state.decision.kind is not DecisionKind.USER_INPUT:
                value = self._decision_command()
            else:
                value = self._buffer.text
            if not value.strip():
                return
            self._history.append_string(value)
            self._buffer.reset()
            self._finish_prompt(value)

        @bindings.add("escape", "enter")
        @bindings.add("escape", "c-m")
        def newline(event) -> None:
            event.current_buffer.insert_text("\n")

        @bindings.add("tab")
        def tab(event) -> None:
            if self._state.decision is not None and self._state.decision.kind is not DecisionKind.USER_INPUT:
                self._move_decision(1)
                return
            buffer = event.current_buffer
            if buffer.complete_state:
                buffer.complete_next()
            else:
                buffer.start_completion(select_first=False)

        @bindings.add("s-tab")
        @bindings.add("left", filter=Condition(lambda: self._decision_active()))
        def previous_decision(event) -> None:
            self._move_decision(-1)

        @bindings.add("right", filter=Condition(lambda: self._decision_active()))
        def next_decision(event) -> None:
            self._move_decision(1)

        @bindings.add("escape")
        def escape(event) -> None:
            if event.current_buffer.complete_state is not None:
                event.current_buffer.cancel_completion()
                return
            decision = self._state.decision
            if decision is not None and decision.kind is DecisionKind.TASK_PLAN:
                self._finish_prompt("/discuss-plan")
                return
            now = self._clock()
            if self._last_escape is not None and now - self._last_escape <= self._window:
                self._last_escape = None
                if self._cancel is not None:
                    asyncio.create_task(self._cancel())
            else:
                self._last_escape = now
            self.application.invalidate()

        @bindings.add("c-c")
        def interrupt(event) -> None:
            if self._buffer.text:
                self._buffer.reset()
                return
            now = self._clock()
            if self._last_interrupt is not None and now - self._last_interrupt <= self._window:
                self._last_interrupt = None
                self._fail_prompt(EOFError())
            else:
                self._last_interrupt = now
            self.application.invalidate()

        @bindings.add("pageup")
        def page_up(event) -> None:
            self._follow_tail = False
            self._body_window.vertical_scroll = max(0, self._body_window.vertical_scroll - 5)
            self.application.invalidate()

        @bindings.add("pagedown")
        def page_down(event) -> None:
            self._body_window.vertical_scroll += 5
            self.application.invalidate()

        @bindings.add("end")
        def end(event) -> None:
            self._follow_tail = True
            self._new_output = False
            self._body_window.vertical_scroll = 10**9
            self.application.invalidate()

        @bindings.add("c-l")
        def redraw(event) -> None:
            event.app.invalidate()

        return bindings

    def _decision_active(self) -> bool:
        return self._state.decision is not None and self._state.decision.kind is not DecisionKind.USER_INPUT

    def _decision_options(self) -> tuple[str, ...]:
        decision = self._state.decision
        if decision is None:
            return ()
        return {
            DecisionKind.TASK_PLAN: ("Approve", "Discuss", "Reject"),
            DecisionKind.ACTION_PLAN: ("Approve once", "Reject"),
            DecisionKind.CLOSE_CONFIRM: ("Close", "Cancel"),
            DecisionKind.USER_INPUT: (),
        }[decision.kind]

    def _decision_command(self) -> str:
        decision = self._state.decision
        assert decision is not None
        commands = {
            DecisionKind.TASK_PLAN: ("/approve-plan", "/discuss-plan", "/reject-plan"),
            DecisionKind.ACTION_PLAN: ("/approve", "/deny"),
            DecisionKind.CLOSE_CONFIRM: ("/close", "/close cancel"),
            DecisionKind.USER_INPUT: (),
        }[decision.kind]
        return commands[self._decision_index % len(commands)]

    def _move_decision(self, amount: int) -> None:
        options = self._decision_options()
        if options:
            self._decision_index = (self._decision_index + amount) % len(options)
            self.application.invalidate()

    def _finish_prompt(self, value: str) -> None:
        future = self._pending_prompt
        if future is not None and not future.done():
            future.set_result(value)

    def _fail_prompt(self, error: BaseException) -> None:
        future = self._pending_prompt
        if future is not None and not future.done():
            future.set_exception(error)

    def _body_text(self) -> FormattedText:
        width = 100
        try:
            width = self.application.output.get_size().columns
        except Exception:
            pass
        text = render_state_plain(self._state, width=max(20, width))
        options = self._decision_options()
        if options:
            lines = text.splitlines()
            if lines and lines[-1].startswith("Choose:"):
                lines.pop()
            text = "\n".join(lines)
            selected = "  ".join(
                f"[{item}]" if index == self._decision_index else item
                for index, item in enumerate(options)
            )
            text = f"{text}\n\nChoose: {selected}"
        text = self._redactor.redact(text)
        fragments: list[tuple[str, str]] = []
        for line in text.splitlines(keepends=True):
            stripped = line.lstrip()
            if stripped.startswith(("YOU", "FLEET", "TOOL", "PLAN REVIEW", "PERMISSION REQUIRED", "INPUT REQUIRED")):
                style = "class:accent"
            elif stripped.startswith("✓"):
                style = "class:success"
            elif stripped.startswith(("×", "ERROR")):
                style = "class:error"
            elif stripped.startswith(("WARNING", "△")):
                style = "class:warning"
            elif stripped.startswith(("▣", "SYSTEM")):
                style = "class:muted"
            else:
                style = ""
            fragments.append((style, line))
        return FormattedText(fragments)

    def _status_text(self) -> FormattedText:
        if self._status_provider is not None:
            value = self._status_provider()
        else:
            footer = self._state.footer
            columns = 100
            try:
                columns = self.application.output.get_size().columns
            except Exception:
                pass
            policy = width_policy(columns)
            parts = [footer.phase.value.upper()]
            if footer.queue_size:
                parts.append(f"queue {footer.queue_size}")
            if policy.show_activity and footer.activity:
                parts.append(footer.activity)
            if policy.show_mode:
                parts.append(footer.mode)
            if policy.show_model:
                parts.append(footer.model)
            value = " | ".join(parts)
        now = self._clock()
        if self._last_escape is not None and now - self._last_escape <= self._window:
            value += " | press Esc again to cancel"
        if self._last_interrupt is not None and now - self._last_interrupt <= self._window:
            value += " | press Ctrl+C again to exit"
        if self._new_output:
            value += " | new output"
        return FormattedText([("class:status", self._redactor.redact(value))])

    def render(self, state: ConsoleViewState) -> None:
        previous = self._state
        if not self._follow_tail and (
            len(state.scrollback) > len(previous.scrollback)
            or (state.active and state.active != previous.active)
        ):
            self._new_output = True
        self._state = state
        if state.decision != previous.decision:
            self._decision_index = 0
        self.application.invalidate()

    def set_cancel_handler(self, handler: Callable[[], Awaitable[None]]) -> None:
        self._cancel = handler

    def set_status_provider(self, status: Callable[[], str]) -> None:
        self._status_provider = status

    def get_size(self) -> tuple[int, int]:
        try:
            size = self.application.output.get_size()
            return size.columns, size.rows
        except Exception:
            return 100, 24

    async def prompt(self, _message: str = "") -> str:
        if self._run_task is None:
            self._run_task = asyncio.create_task(self.application.run_async())
            await asyncio.sleep(0)
        loop = asyncio.get_running_loop()
        self._pending_prompt = loop.create_future()
        try:
            return await self._pending_prompt
        finally:
            self._pending_prompt = None

    async def close(self) -> None:
        if self._run_task is None:
            return
        if not self.application.is_done:
            self.application.exit()
        await asyncio.gather(self._run_task, return_exceptions=True)
        self._run_task = None
