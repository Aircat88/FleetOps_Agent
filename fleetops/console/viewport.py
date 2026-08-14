"""Viewport-only prompt_toolkit control for retained Console entries."""

from __future__ import annotations

from collections.abc import Callable

from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.layout.controls import UIContent, UIControl
from prompt_toolkit.mouse_events import MouseEvent, MouseEventType

from fleetops.console.entry_store import ConsoleEntryStore


class ConsoleViewport:
    def __init__(self) -> None:
        self.follow_tail = True
        self.top_visual_line = 0
        self.viewport_height = 1
        self.layout_width = 1
        self.unseen_entry_count = 0
        self.unseen_visual_line_count = 0
        self._anchor: tuple[str, int] | None = None

    def sync(self, lines: tuple[tuple[str, int, StyleAndTextTuples], ...], changed: tuple[str, ...]) -> None:
        if self.follow_tail:
            self.top_visual_line = max(0, len(lines) - self.viewport_height)
            self.clear_unseen()
        elif changed:
            self.unseen_entry_count += len(changed)
            self.unseen_visual_line_count += sum(1 for entry_id, _, _ in lines if entry_id in changed)
        self._capture_anchor(lines)

    def set_size(self, lines: tuple[tuple[str, int, StyleAndTextTuples], ...], *, width: int, height: int) -> None:
        self.viewport_height = max(1, height)
        if width != self.layout_width and self._anchor is not None:
            entry_id, entry_line = self._anchor
            candidates = [
                (index, item_line)
                for index, (item_id, item_line, _) in enumerate(lines)
                if item_id == entry_id
            ]
            if candidates:
                self.top_visual_line = min(
                    candidates, key=lambda item: abs(item[1] - entry_line)
                )[0]
        self.layout_width = width
        if self.follow_tail:
            self.top_visual_line = max(0, len(lines) - self.viewport_height)
        self._capture_anchor(lines)

    def scroll(self, lines: tuple[tuple[str, int, StyleAndTextTuples], ...], amount: int) -> None:
        tail = max(0, len(lines) - self.viewport_height)
        current = tail if self.follow_tail else self.top_visual_line
        self.top_visual_line = max(0, min(tail, current + amount))
        self.follow_tail = self.top_visual_line == tail
        if self.follow_tail:
            self.clear_unseen()
        self._capture_anchor(lines)

    def clear_unseen(self) -> None:
        self.unseen_entry_count = 0
        self.unseen_visual_line_count = 0

    def _capture_anchor(self, lines: tuple[tuple[str, int, StyleAndTextTuples], ...]) -> None:
        if lines:
            entry_id, line, _ = lines[min(self.top_visual_line, len(lines) - 1)]
            self._anchor = entry_id, line


class ConsoleViewportControl(UIControl):
    def __init__(
        self, store: ConsoleEntryStore, viewport: ConsoleViewport, *,
        invalidate: Callable[[], None],
        decision_click: Callable[[int, MouseEvent], None] | None = None,
    ) -> None:
        self._store = store
        self._viewport = viewport
        self._invalidate = invalidate
        self._decision_click = decision_click
        self._lines: tuple[tuple[str, int, StyleAndTextTuples], ...] = ()

    @property
    def lines(self) -> tuple[tuple[str, int, StyleAndTextTuples], ...]:
        return self._lines

    def refresh(self, *, width: int, changed: tuple[str, ...]) -> None:
        self._lines = self._store.visual_lines(width=max(1, width))
        self._viewport.sync(self._lines, changed)

    def create_content(self, width: int, height: int) -> UIContent:
        self._lines = self._store.visual_lines(width=max(1, width))
        self._viewport.set_size(self._lines, width=max(1, width), height=max(1, height))
        start = self._viewport.top_visual_line
        visible = self._lines[start:start + height]

        def get_line(index: int) -> StyleAndTextTuples:
            return visible[index][2] if index < len(visible) else [("", "")]

        return UIContent(get_line=get_line, line_count=len(visible), show_cursor=False)

    def mouse_handler(self, mouse_event: MouseEvent):
        if mouse_event.event_type is MouseEventType.SCROLL_UP:
            self._viewport.scroll(self._lines, -3)
            self._invalidate()
            return None
        if mouse_event.event_type is MouseEventType.SCROLL_DOWN:
            self._viewport.scroll(self._lines, 3)
            self._invalidate()
            return None
        if mouse_event.event_type is MouseEventType.MOUSE_UP and self._decision_click is not None:
            visible_index = self._viewport.top_visual_line + mouse_event.position.y
            if 0 <= visible_index < len(self._lines):
                text = "".join(fragment[1] for fragment in self._lines[visible_index][2])
                choices = (
                    ("Approve once", "Approve for session", "Reject")
                    if "Approve once" in text else (
                        ("Close", "Cancel") if "Close" in text and "Cancel" in text else ()
                    )
                )
                for index, choice in enumerate(choices):
                    start = text.find(choice)
                    if start <= mouse_event.position.x < start + len(choice):
                        self._decision_click(index, mouse_event)
                        return None
        return NotImplemented
