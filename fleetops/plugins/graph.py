"""Deterministic validation and topological ordering of plugin dependencies."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from fleetops.plugins.contracts import PluginDescriptor, ServiceKey


class PluginGraphError(ValueError):
    pass


def topological_order(
    descriptors: Iterable[PluginDescriptor],
    core_services: Iterable[ServiceKey[object]] = (),
) -> tuple[PluginDescriptor, ...]:
    items = tuple(sorted(descriptors, key=lambda item: item.plugin_id))
    by_id = {item.plugin_id: item for item in items}
    if len(by_id) != len(items):
        raise PluginGraphError("duplicate plugin id")
    providers: dict[tuple[str, int], str] = {
        key.identity: "fleetops.core" for key in core_services
    }
    for descriptor in items:
        for key in descriptor.provides:
            owner = providers.get(key.identity)
            if owner is not None:
                raise PluginGraphError(
                    f"duplicate provider for {key.name}@{key.contract_version}: {owner}, {descriptor.plugin_id}"
                )
            providers[key.identity] = descriptor.plugin_id
    edges: dict[str, set[str]] = {item.plugin_id: set() for item in items}
    indegree = {item.plugin_id: 0 for item in items}
    for descriptor in items:
        for required in descriptor.requires:
            provider = providers.get(required.identity)
            if provider is None:
                raise PluginGraphError(
                    f"missing service {required.name}@{required.contract_version} required by {descriptor.plugin_id}"
                )
            if provider == descriptor.plugin_id:
                raise PluginGraphError(f"plugin {provider} depends on itself")
            if provider in by_id and descriptor.plugin_id not in edges[provider]:
                edges[provider].add(descriptor.plugin_id)
                indegree[descriptor.plugin_id] += 1
    ready = sorted(item for item, degree in indegree.items() if degree == 0)
    ordered: list[PluginDescriptor] = []
    while ready:
        current = ready.pop(0)
        ordered.append(by_id[current])
        for dependent in sorted(edges[current]):
            indegree[dependent] -= 1
            if indegree[dependent] == 0:
                ready.append(dependent)
                ready.sort()
    if len(ordered) != len(items):
        remaining = sorted(item for item, degree in indegree.items() if degree)
        raise PluginGraphError(f"plugin dependency cycle: {' -> '.join(remaining)}")
    return tuple(ordered)
