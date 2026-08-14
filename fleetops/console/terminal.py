"""One prompt_toolkit Application that owns the interactive terminal."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from pathlib import Path
import time

from prompt_toolkit.application import Application
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.data_structures import Point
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
from prompt_toolkit.mouse_events import MouseEvent, MouseEventType
from prompt_toolkit.styles import Style
from prompt_toolkit.utils import get_cwidth

from fleetops.console.commands import CommandRegistry, DEFAULT_COMMAND_REGISTRY
from fleetops.console.entry_store import ConsoleEntryStore
from fleetops.console.renderers import render_state_plain
from fleetops.console.theme import ConsoleTheme, select_theme, width_policy
from fleetops.console.view_model import ConsoleViewState, DecisionKind
from fleetops.console.viewport import ConsoleViewport, ConsoleViewportControl
from fleetops.security.redaction import SecretRedactor


def _interaction_accepts_text(state: ConsoleViewState) -> bool:
    decision = state.decision
    if decision is None or decision.kind is not DecisionKind.INTERACTION:
        return False
    return getattr(decision.value, "kind", None) != "approval"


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
        self._submitted: asyncio.Queue[str | BaseException] = asyncio.Queue()
        self._run_task: asyncio.Task[object] | None = None
        self._decision_index = 0
        self._decision_submitting = False
        self._entries = ConsoleEntryStore(self._redactor)
        self._viewport = ConsoleViewport()
        self._compat_body_snapshot: FormattedText | None = None

        self._history = InMemoryHistory()
        self._buffer = Buffer(
            multiline=True,
            history=self._history,
            completer=ConsoleCompleter(registry, self._workspace),
            complete_while_typing=True,
        )
        self._bindings = self._create_bindings()
        self._body = ConsoleViewportControl(
            self._entries, self._viewport,
            invalidate=lambda: self.application.invalidate(),
            decision_click=self._click_decision,
        )
        self._queue = FormattedTextControl(self._queue_text, focusable=False)
        self._status = FormattedTextControl(self._status_text, focusable=False)
        composer = Window(
            BufferControl(buffer=self._buffer),
            height=Dimension(min=1, max=6),
            wrap_lines=True,
            dont_extend_height=True,
        )
        self._body_window = Window(
            self._body, wrap_lines=False, always_hide_cursor=True,
        )
        root = HSplit(
            (
                self._body_window,
                ConditionalContainer(
                    Window(
                        self._queue,
                        height=Dimension(min=1, max=4),
                        wrap_lines=True,
                        style="class:warning",
                    ),
                    filter=Condition(lambda: bool(self._state.queue)),
                ),
                Window(height=1, char="─"),
                ConditionalContainer(
                    composer,
                    filter=Condition(lambda: (
                        self._state.decision is None
                        or _interaction_accepts_text(self._state)
                    )),
                ),
                Window(self._status, height=1),
            )
        )
        self.application: Application[object] = Application(
            layout=Layout(root, focused_element=composer),
            key_bindings=self._bindings,
            full_screen=True,
            mouse_support=True,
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

    # Kept as read-only compatibility accessors for existing integrations.
    @property
    def _follow_tail(self) -> bool:
        return self._viewport.follow_tail

    @property
    def _new_output(self) -> bool:
        return self._viewport.unseen_entry_count > 0

    def _create_bindings(self) -> KeyBindings:
        bindings = KeyBindings()

        @bindings.add("enter")
        def submit(event) -> None:
            if self._state.decision is not None and not _interaction_accepts_text(self._state):
                if self._decision_submitting:
                    return
                value = self._decision_command()
                self._decision_submitting = True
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
            if self._state.decision is not None and not _interaction_accepts_text(self._state):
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
            self._scroll_body(-(max(2, self._viewport.viewport_height - 2)))

        @bindings.add("pagedown")
        def page_down(event) -> None:
            self._scroll_body(max(2, self._viewport.viewport_height - 2))

        @bindings.add("end")
        def end(event) -> None:
            self._scroll_body(10**9)

        @bindings.add("c-l")
        def redraw(event) -> None:
            event.app.invalidate()

        return bindings

    def _decision_active(self) -> bool:
        return self._state.decision is not None and not _interaction_accepts_text(self._state)

    def _decision_options(
        self, state: ConsoleViewState | None = None
    ) -> tuple[str, ...]:
        current = state or self._state
        decision = current.decision
        if decision is None:
            return ()
        if _interaction_accepts_text(current):
            return ()
        return {
            DecisionKind.INTERACTION: (
                "Approve once",
                "Approve for session",
                "Reject",
            ),
            DecisionKind.CLOSE_CONFIRM: ("Close", "Cancel"),
        }[decision.kind]

    def _decision_command(self) -> str:
        decision = self._state.decision
        assert decision is not None
        commands = {
            DecisionKind.INTERACTION: ("/approve", "/approve-session", "/deny"),
            DecisionKind.CLOSE_CONFIRM: ("/close", "/close cancel"),
        }[decision.kind]
        return commands[self._decision_index % len(commands)]

    def _move_decision(self, amount: int) -> None:
        options = self._decision_options()
        if options and not self._decision_submitting:
            self._decision_index = (self._decision_index + amount) % len(options)
            self.application.invalidate()

    def _click_decision(self, index: int, mouse_event: MouseEvent) -> None:
        if (
            mouse_event.event_type is not MouseEventType.MOUSE_UP
            or self._decision_submitting
        ):
            return
        self._decision_index = index
        command = self._decision_command()
        self._decision_submitting = True
        self._history.append_string(command)
        self._finish_prompt(command)
        self.application.invalidate()

    def _finish_prompt(self, value: str) -> None:
        self._submitted.put_nowait(value)

    def _fail_prompt(self, error: BaseException) -> None:
        self._submitted.put_nowait(error)

    def _body_cursor_position(self) -> Point:
        return Point(x=0, y=self._viewport.top_visual_line)

    def _scroll_body(self, amount: int) -> None:
        if amount < 0 and self._compat_body_snapshot is None:
            self._compat_body_snapshot = self._body_text()
        self._viewport.scroll(self._body.lines, amount)
        if self._viewport.follow_tail:
            self._compat_body_snapshot = None
        if hasattr(self, "application"):
            self.application.invalidate()

    def _queue_text(self) -> str:
        lines = []
        for index, item in enumerate(self._state.queue[:3], start=1):
            preview = " ".join(item.text.split())
            lines.append(f"QUEUED [{index}] {preview[:120]}  /edit {index}  /drop {index}")
        remaining = len(self._state.queue) - len(lines)
        if remaining > 0:
            lines.append(f"... and {remaining} more; use /queue")
        return "\n".join(lines)

    def _body_text(self) -> FormattedText:
        """Compatibility-only snapshot used by narrow unit tests, never by the UIControl."""
        if self._compat_body_snapshot is not None and not self._viewport.follow_tail:
            return self._compat_body_snapshot
        width = 100
        try:
            width = self.application.output.get_size().columns
        except Exception:
            pass
        body_state = self._state
        text = render_state_plain(body_state, width=max(20, width))
        options = self._decision_options(body_state)
        if options:
            lines = text.splitlines()
            if lines and lines[-1].startswith("Choose:"):
                lines.pop()
            text = "\n".join(lines)
            selected = "  ".join(
                f"[{item}]" if index == self._decision_index else item
                for index, item in enumerate(options)
            )
            text = (
                f"{text}\n\nChoose: {selected}"
                "\n←/→ or Tab select · Enter confirm · mouse click"
            )
        text = self._redactor.redact(text)
        fragments = []
        for line in text.splitlines(keepends=True):
            stripped = line.lstrip()
            if stripped.startswith("Choose:") and options:
                prefix = line[:len(line) - len(stripped)] + "Choose: "
                fragments.append(("class:muted", prefix))
                for index, item in enumerate(options):
                    label = f"[{item}]" if index == self._decision_index else item
                    suffix = "  " if index < len(options) - 1 else "\n"
                    fragments.append((
                        "class:accent" if index == self._decision_index else "",
                        label + suffix,
                        lambda event, choice=index: self._click_decision(choice, event),
                    ))
                continue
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
        result = FormattedText(fragments)
        return result

    def _status_text(self) -> FormattedText:
        now = self._clock()
        columns = 100
        try:
            columns = self.application.output.get_size().columns
        except Exception:
            pass
        if self._status_provider is not None:
            value = self._status_provider()
        else:
            footer = self._state.footer
            policy = width_policy(columns)
            parts = [footer.phase.value.upper()]
            if self._last_escape is not None and now - self._last_escape <= self._window:
                parts.append("press Esc again to cancel")
            if self._last_interrupt is not None and now - self._last_interrupt <= self._window:
                parts.append("press Ctrl+C again to exit")
            if policy.show_activity and footer.activity:
                parts.append(footer.activity)
            if self._viewport.unseen_entry_count:
                parts.append(f"{self._viewport.unseen_entry_count} new entries")
            context = footer.context
            if context is not None and columns >= 80:
                if context.context_window_tokens is not None:
                    denominator = context.usable_input_tokens or context.context_window_tokens
                    percent = round(context.estimated_input_tokens * 100 / denominator) if denominator else 0
                    context_value = (
                        f"context ~{context.estimated_input_tokens:,}/{denominator:,} {percent}%"
                        if columns >= 120 else f"context {percent}%"
                    )
                    if context.compaction_applied:
                        context_value += " · compacted"
                    parts.append(context_value)
            if footer.queue_size:
                parts.append(f"queue {footer.queue_size}")
            if policy.show_mode:
                parts.append(footer.mode)
            if policy.show_model:
                parts.append(footer.model)
            value = " | ".join(parts)
        value = _truncate_cells(value, columns)
        return FormattedText([("class:status", self._redactor.redact(value))])

    def render(self, state: ConsoleViewState) -> None:
        previous = self._state
        if state.decision is not None and state.decision != previous.decision:
            self._viewport.follow_tail = True
            self._viewport.clear_unseen()
        self._state = state
        columns, _ = self.get_size()
        changed = self._entries.sync(state, width=max(20, columns))
        self._body.refresh(width=max(20, columns), changed=changed)
        if (
            state.composer.draft != previous.composer.draft
            and state.composer.draft != self._buffer.text
        ):
            cursor = max(0, min(state.composer.cursor, len(state.composer.draft)))
            self._buffer.set_document(Document(
                state.composer.draft, cursor_position=cursor
            ))
        if state.decision != previous.decision:
            self._decision_index = 0
            self._decision_submitting = False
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
        value = await self._submitted.get()
        if isinstance(value, BaseException):
            raise value
        return value

    async def close(self) -> None:
        if self._run_task is None:
            return
        if not self.application.is_done:
            self.application.exit()
        await asyncio.gather(self._run_task, return_exceptions=True)
        self._run_task = None


def _truncate_cells(value: str, width: int) -> str:
    if width <= 0 or get_cwidth(value) <= width:
        return value if width > 0 else ""
    result: list[str] = []
    used = 0
    for character in value:
        character_width = max(0, get_cwidth(character))
        if used + character_width > max(0, width - 1):
            break
        result.append(character)
        used += character_width
    return "".join(result) + "…"
