"""Closed, explicit plugin catalog."""

from __future__ import annotations

from collections.abc import Iterable

from fleetops.plugins.contracts import PluginFactory
from fleetops.plugins.memory.module import MemoryPluginFactory
from fleetops.plugins.knowledge.module import KnowledgePluginFactory


BUILTIN_PLUGIN_FACTORIES: tuple[PluginFactory, ...] = (MemoryPluginFactory(), KnowledgePluginFactory(),)


class PluginCatalogError(ValueError):
    pass


class PluginCatalog:
    def __init__(self, factories: Iterable[PluginFactory] = BUILTIN_PLUGIN_FACTORIES) -> None:
        values = tuple(factories)
        ids = [factory.descriptor.plugin_id for factory in values]
        if len(ids) != len(set(ids)):
            raise PluginCatalogError("duplicate plugin factory id")
        self._factories = values

    @property
    def factories(self) -> tuple[PluginFactory, ...]:
        return self._factories

    def by_id(self) -> dict[str, PluginFactory]:
        return {factory.descriptor.plugin_id: factory for factory in self._factories}
