"""Safe incremental projection of one explicitly allowed JSON string field."""

from __future__ import annotations

import json


class JsonStringFieldProjector:
    """Emit decoded additions to a top-level JSON string without exposing siblings."""

    def __init__(self, field: str) -> None:
        if not field:
            raise ValueError("field must not be empty")
        self._field = field
        self._source = ""
        self._emitted = ""
        self._closed = False

    def feed(self, value: str) -> str:
        if self._closed or not value:
            return ""
        self._source += value
        decoded, closed = _top_level_string_prefix(self._source, self._field)
        if decoded is None:
            return ""
        delta = decoded[len(self._emitted):]
        self._emitted = decoded
        self._closed = closed
        return delta


def _top_level_string_prefix(source: str, field: str) -> tuple[str | None, bool]:
    depth = 0
    index = 0
    while index < len(source):
        character = source[index]
        if character == "{":
            depth += 1
            index += 1
            continue
        if character == "}":
            depth = max(0, depth - 1)
            index += 1
            continue
        if character != '"':
            index += 1
            continue
        raw, end, closed = _raw_json_string(source, index + 1)
        if not closed:
            return None, False
        if depth != 1:
            index = end + 1
            continue
        try:
            key = json.loads('"' + raw + '"')
        except (ValueError, TypeError):
            return None, False
        cursor = end + 1
        while cursor < len(source) and source[cursor].isspace():
            cursor += 1
        if cursor >= len(source) or source[cursor] != ":":
            index = end + 1
            continue
        if key != field:
            index = cursor + 1
            continue
        cursor += 1
        while cursor < len(source) and source[cursor].isspace():
            cursor += 1
        if cursor >= len(source) or source[cursor] != '"':
            return None, False
        value_raw, _, value_closed = _raw_json_string(source, cursor + 1)
        decoded = _decode_complete_prefix(value_raw, closed=value_closed)
        return decoded, value_closed
    return None, False


def _raw_json_string(source: str, start: int) -> tuple[str, int, bool]:
    escaped = False
    for index in range(start, len(source)):
        character = source[index]
        if escaped:
            escaped = False
            continue
        if character == "\\":
            escaped = True
            continue
        if character == '"':
            return source[start:index], index, True
    return source[start:], len(source), False


def _decode_complete_prefix(raw: str, *, closed: bool) -> str:
    if closed:
        try:
            return json.loads('"' + raw + '"')
        except (ValueError, TypeError):
            return ""
    end = len(raw)
    while end >= 0:
        try:
            return json.loads('"' + raw[:end] + '"')
        except (ValueError, TypeError):
            end -= 1
    return ""
