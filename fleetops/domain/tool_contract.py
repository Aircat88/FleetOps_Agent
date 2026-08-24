"""Stable Tool execution identity shared across architectural boundaries."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ToolContractSnapshot:
    """The complete frozen execution identity of one visible Tool."""

    name: str
    owner_plugin_id: str
    definition_hash: str
    binding_hash: str

    def __post_init__(self) -> None:
        if not all(
            value.strip()
            for value in (
                self.name,
                self.owner_plugin_id,
                self.definition_hash,
                self.binding_hash,
            )
        ):
            raise ValueError("Tool contract snapshot fields must not be blank")

    def as_dict(self) -> dict[str, str]:
        return {
            "name": self.name,
            "owner_plugin_id": self.owner_plugin_id,
            "definition_hash": self.definition_hash,
            "binding_hash": self.binding_hash,
        }
