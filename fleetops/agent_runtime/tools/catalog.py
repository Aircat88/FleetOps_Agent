"""Immutable Tool definition catalog without handlers or execution."""

from collections.abc import Iterable
from dataclasses import dataclass

from fleetops.agent_runtime.tools.types import ToolDefinition


class DuplicateToolError(ValueError):
    def __init__(self, name: str) -> None:
        self.name = name
        super().__init__(f"Duplicate tool definition: {name}")


@dataclass(frozen=True, slots=True)
class ToolsetSnapshot:
    definitions: tuple[ToolDefinition, ...]
    names: tuple[str, ...]


class ToolCatalog:
    def __init__(self, definitions: Iterable[ToolDefinition]) -> None:
        by_name: dict[str, ToolDefinition] = {}
        for definition in definitions:
            if definition.name in by_name:
                raise DuplicateToolError(definition.name)
            by_name[definition.name] = definition
        self._definitions = tuple(sorted(by_name.values(), key=lambda item: item.name))
        self._by_name = {definition.name: definition for definition in self._definitions}

    def get_definition(self, name: str) -> ToolDefinition | None:
        return self._by_name.get(name)

    def definitions(self) -> tuple[ToolDefinition, ...]:
        return self._definitions

    def snapshot(self) -> ToolsetSnapshot:
        return ToolsetSnapshot(
            definitions=self._definitions,
            names=tuple(item.name for item in self._definitions),
        )
