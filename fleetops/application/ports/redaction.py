"""Text redaction boundary."""

from typing import Protocol


class Redactor(Protocol):
    def redact(self, text: str) -> str: ...

