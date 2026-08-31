"""Deterministic text redaction used before Evidence, events, and ToolResult."""

import re


_BEARER = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+")
_API_KEY = re.compile(
    r"(?i)\b(api[_-]?key|token|secret)\s*[:=]\s*['\"]?[^\s,'\"]+"
)
_PRIVATE_KEY = re.compile(
    r"-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----",
    re.DOTALL,
)


class SecretRedactor:
    def __init__(self, secrets: tuple[str, ...] = ()) -> None:
        self._secrets = tuple(item for item in secrets if item)

    def redact(self, text: str) -> str:
        result = text
        for secret in self._secrets:
            result = result.replace(secret, "[REDACTED]")
        result = _BEARER.sub("Bearer [REDACTED]", result)
        result = _API_KEY.sub(lambda match: f"{match.group(1)}=[REDACTED]", result)
        return _PRIVATE_KEY.sub("[REDACTED PRIVATE KEY]", result)

    def replace_secrets(self, secrets: tuple[str, ...]) -> None:
        """Atomically publish a new redaction snapshot for model credentials."""
        # Keep previously published values for the process lifetime.  Active
        # Runs may still emit data through an older model snapshot.
        self._secrets = tuple(dict.fromkeys((*self._secrets, *(item for item in secrets if item))))
