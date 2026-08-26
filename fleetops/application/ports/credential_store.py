"""Credential resolution boundary; resolved secrets are deliberately non-serializable."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from fleetops.domain.machine import CredentialRef


class CredentialKind(StrEnum):
    PASSWORD = "password"
    PRIVATE_KEY = "private_key"


@dataclass(frozen=True, slots=True)
class ResolvedCredential:
    kind: CredentialKind
    _secret: str
    _passphrase: str | None = None

    def reveal(self) -> str:
        return self._secret

    def passphrase(self) -> str | None:
        return self._passphrase

    def __repr__(self) -> str:
        return f"ResolvedCredential(kind={self.kind.value!r}, secret='[REDACTED]')"

    def __reduce__(self):
        raise TypeError("ResolvedCredential cannot be serialized")


class CredentialStore(Protocol):
    async def resolve(self, reference: CredentialRef) -> ResolvedCredential: ...
    async def put(
        self, ref: str, kind: CredentialKind, secret: str, *, passphrase: str | None = None
    ) -> CredentialRef: ...
