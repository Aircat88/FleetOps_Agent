"""Runtime-safe immutable snapshot of servers authorized for one Run."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


@dataclass(frozen=True, slots=True)
class RemoteScopeContext:
    revision: int
    source_project_scope_revision: int | None
    machine_ids: tuple[str, ...]
    machines: tuple[Mapping[str, Any], ...]

    def __post_init__(self) -> None:
        if self.revision < 1:
            raise ValueError("remote scope revision must be positive")
        if self.source_project_scope_revision is not None and self.source_project_scope_revision < 1:
            raise ValueError("remote project scope revision must be positive")
        if len(self.machine_ids) != len(set(self.machine_ids)):
            raise ValueError("remote scope machine IDs must be unique")

    def as_dict(self) -> dict[str, object]:
        return {
            "revision": self.revision,
            "source_project_scope_revision": self.source_project_scope_revision,
            "machine_ids": list(self.machine_ids),
            "machines": [dict(item) for item in self.machines],
        }
