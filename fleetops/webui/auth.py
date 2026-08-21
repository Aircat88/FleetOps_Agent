"""Short-lived bearer tokens and local-browser origin policy."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from secrets import token_urlsafe
from typing import Callable
from urllib.parse import urlsplit


@dataclass(frozen=True, slots=True)
class IssuedToken:
    value: str
    expires_at: datetime


class WebUITokenManager:
    def __init__(
        self,
        *,
        ttl: timedelta = timedelta(minutes=15),
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self._ttl = ttl
        self._clock = clock
        self._tokens: dict[str, datetime] = {}

    def issue(self) -> IssuedToken:
        now = self._clock().astimezone(timezone.utc)
        self._purge(now)
        value = token_urlsafe(32)
        expires_at = now + self._ttl
        self._tokens[value] = expires_at
        return IssuedToken(value=value, expires_at=expires_at)

    def validate(self, value: str | None) -> bool:
        if not value:
            return False
        now = self._clock().astimezone(timezone.utc)
        self._purge(now)
        expires_at = self._tokens.get(value)
        return expires_at is not None and expires_at > now

    def _purge(self, now: datetime) -> None:
        expired = [token for token, expiry in self._tokens.items() if expiry <= now]
        for token in expired:
            self._tokens.pop(token, None)


def bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, separator, value = authorization.partition(" ")
    if not separator or scheme.lower() != "bearer" or not value.strip():
        return None
    return value.strip()


def is_local_origin(origin: str | None) -> bool:
    if origin is None:
        return True
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and parsed.hostname in {
        "127.0.0.1",
        "localhost",
        "::1",
    }
