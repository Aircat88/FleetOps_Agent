"""Deny-pattern matching for local and remote command safety checks."""

from __future__ import annotations

import re


class DenyPatternMatcher:
    """Check command text against configured deny patterns."""

    def __init__(self, patterns: tuple[tuple[str, str, str], ...]) -> None:
        self._patterns: tuple[tuple[re.Pattern, str, str], ...] = tuple(
            (re.compile(entry[0], re.IGNORECASE), entry[1], entry[2])
            for entry in patterns
        )

    def check(self, command_text: str) -> tuple[str, str] | None:
        """Return (severity, description) if denied, or None if allowed."""
        for regex, severity, description in self._patterns:
            if regex.search(command_text):
                return (severity, description)
        return None

    @classmethod
    def empty(cls) -> "DenyPatternMatcher":
        return cls(())

    @classmethod
    def from_config(cls, config: object, *, target: str) -> "DenyPatternMatcher":
        """Build from config for 'local' or 'remote' target."""
        entries = config.local if target == "local" else config.remote
        patterns = tuple(
            (entry.pattern, entry.severity, entry.description)
            for entry in entries
        )
        return cls(patterns)
