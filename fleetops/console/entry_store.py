"""Retained, redacted Console entries with per-entry visual-line caches."""

from __future__ import annotations

from dataclasses import dataclass

from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.utils import get_cwidth

from fleetops.console.renderers import render_active, render_entry
from fleetops.console.view_model import ConsoleViewState, DecisionKind
from fleetops.security.redaction import SecretRedactor


@dataclass(slots=True)
class EntryLayout:
    width: int
    revision: int
    lines: tuple[StyleAndTextTuples, ...]


class ConsoleEntryStore:
    """Owns retained entry text and only rebuilds layouts that actually changed."""

    def __init__(self, redactor: SecretRedactor) -> None:
        self._redactor = redactor
        self._entries: dict[str, tuple[int, str]] = {}
        self._sources: dict[str, object] = {}
        self._order: tuple[str, ...] = ()
        self._layouts: dict[str, EntryLayout] = {}
        self._render_width: int | None = None
        self._flat_width: int | None = None
        self._flat_lines: tuple[tuple[str, int, StyleAndTextTuples], ...] = ()
        self._flat_order: tuple[str, ...] = ()
        self._flat_revisions: dict[str, int] = {}
        self._flat_ranges: dict[str, tuple[int, int]] = {}
        self.static_layout_rebuilds = 0
        self.active_layout_rebuilds = 0
        self.visual_index_rebuilds = 0

    def sync(self, state: ConsoleViewState, *, width: int) -> tuple[str, ...]:
        """Apply state changes and return ids whose visible representation changed."""
        width_changed = self._render_width != width
        contents: list[tuple[str, object, bool]] = []
        for entry in state.scrollback:
            contents.append((entry.entry_id, entry, False))
        if state.active is not None:
            contents.append((state.active.key, state.active, True))
        if state.decision is not None and state.decision.kind is DecisionKind.CLOSE_CONFIRM:
            contents.append(("decision:close", "CLOSE SESSION\nChoose: [Close]  Cancel", True))
        if state.notice is not None:
            contents.append(("notice:current", state.notice, True))
        changed: list[str] = []
        new_entries: dict[str, tuple[int, str]] = {}
        new_sources: dict[str, object] = {}
        for entry_id, source, active in contents:
            previous = self._entries.get(entry_id)
            source_changed = self._sources.get(entry_id) != source
            if previous is not None and not source_changed and not width_changed:
                new_entries[entry_id] = previous
                new_sources[entry_id] = source
                continue
            if isinstance(source, str):
                text = source
            elif active and hasattr(source, "kind") and hasattr(source, "key"):
                text = render_active(source, width=width)
            elif entry_id == "notice:current":
                text = str(getattr(source, "message", ""))
            else:
                text = render_entry(source, width=width)
            # Redaction happens before any retained layout cache is populated.
            text = self._redactor.redact(text)
            revision = 1 if previous is None else previous[0] + (previous[1] != text)
            new_entries[entry_id] = (revision, text)
            new_sources[entry_id] = source
            if previous is None or previous[1] != text:
                self._layouts.pop(entry_id, None)
                changed.append(entry_id)
                if active:
                    self.active_layout_rebuilds += 1
                else:
                    self.static_layout_rebuilds += 1
        removed = set(self._entries) - set(new_entries)
        for entry_id in removed:
            self._layouts.pop(entry_id, None)
        self._entries = new_entries
        self._sources = new_sources
        self._order = tuple(entry_id for entry_id, _, _ in contents)
        self._render_width = width
        return tuple(changed)

    def layout(self, entry_id: str, *, width: int) -> EntryLayout:
        revision, text = self._entries[entry_id]
        cached = self._layouts.get(entry_id)
        if cached is not None and cached.width == width and cached.revision == revision:
            return cached
        layout = EntryLayout(width, revision, tuple(_visual_lines(text, width)))
        self._layouts[entry_id] = layout
        return layout

    def visual_lines(self, *, width: int) -> tuple[tuple[str, int, StyleAndTextTuples], ...]:
        revisions = {entry_id: self._entries[entry_id][0] for entry_id in self._order}
        if (
            self._flat_width == width
            and self._flat_order == self._order
            and self._flat_revisions == revisions
        ):
            return self._flat_lines
        changed = tuple(
            entry_id for entry_id in self._order
            if self._flat_revisions.get(entry_id) != revisions[entry_id]
        )
        if (
            self._flat_width == width
            and self._flat_order == self._order
            and changed == self._order[-1:]
            and changed[0] in self._flat_ranges
        ):
            entry_id = changed[0]
            start, _ = self._flat_ranges[entry_id]
            replacement = self._entry_lines(entry_id, width=width)
            self._flat_lines = self._flat_lines[:start] + replacement
            self._flat_ranges[entry_id] = (start, len(self._flat_lines))
            self._flat_revisions = revisions
            return self._flat_lines
        lines: list[tuple[str, int, StyleAndTextTuples]] = []
        ranges: dict[str, tuple[int, int]] = {}
        for entry_id in self._order:
            start = len(lines)
            lines.extend(self._entry_lines(entry_id, width=width))
            ranges[entry_id] = (start, len(lines))
        self._flat_width = width
        self._flat_lines = tuple(lines)
        self._flat_order = self._order
        self._flat_revisions = revisions
        self._flat_ranges = ranges
        self.visual_index_rebuilds += 1
        return self._flat_lines

    def _entry_lines(
        self, entry_id: str, *, width: int
    ) -> tuple[tuple[str, int, StyleAndTextTuples], ...]:
        layout = self.layout(entry_id, width=width)
        return (
            *((entry_id, index, value) for index, value in enumerate(layout.lines)),
            (entry_id, len(layout.lines), [("", "")]),
        )


def _visual_lines(text: str, width: int) -> tuple[StyleAndTextTuples, ...]:
    maximum = max(1, width)
    result: list[StyleAndTextTuples] = []
    for logical in text.splitlines() or [""]:
        style = _line_style(logical)
        line = ""
        cell_width = 0
        for character in logical:
            character_width = max(1, get_cwidth(character))
            if line and cell_width + character_width > maximum:
                result.append([(style, line)])
                line, cell_width = "", 0
            line += character
            cell_width += character_width
        result.append([(style, line)])
    return tuple(result or [[("", "")]])


def _line_style(line: str) -> str:
    stripped = line.lstrip()
    if stripped.startswith((
        "YOU", "FLEET", "TOOL", "PLAN REVIEW", "PERMISSION REQUIRED",
        "INPUT REQUIRED",
    )):
        return "class:accent"
    if stripped.startswith("✓"):
        return "class:success"
    if stripped.startswith(("×", "ERROR")):
        return "class:error"
    if stripped.startswith(("WARNING", "△", "!")):
        return "class:warning"
    if stripped.startswith(("▣", "SYSTEM", "−")):
        return "class:muted"
    return ""
