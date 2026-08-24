"""A0 contract used only by plugin closure tests."""

from __future__ import annotations

from typing import Protocol

from fleetops.application.ports.plugin import ServiceKey


class SyntheticEchoService(Protocol):
    def echo(self, value: str) -> str: ...


SYNTHETIC_ECHO_SERVICE: ServiceKey[SyntheticEchoService] = ServiceKey("synthetic.echo", 1)
