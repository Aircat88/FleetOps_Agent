"""Capability-limited Service resolver."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TypeVar

from fleetops.plugins.contracts import ServiceKey, ServiceResolver

T = TypeVar("T")


class UndeclaredServiceError(LookupError):
    pass


class MissingServiceError(LookupError):
    pass


class DeclaredServiceResolver(ServiceResolver):
    def __init__(self, allowed: tuple[ServiceKey[object], ...], values: Mapping[tuple[str, int], object]) -> None:
        self._allowed = frozenset(key.identity for key in allowed)
        self._values = values

    def require(self, key: ServiceKey[T]) -> T:
        if key.identity not in self._allowed:
            raise UndeclaredServiceError(f"Service is not declared: {key.name}@{key.contract_version}")
        try:
            value = self._values[key.identity]
        except KeyError as exc:
            raise MissingServiceError(f"Service is unavailable: {key.name}@{key.contract_version}") from exc
        return value  # type: ignore[return-value]
