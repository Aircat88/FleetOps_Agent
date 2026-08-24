"""Reusable assertions for plugin author contract tests."""

from __future__ import annotations

from fleetops.plugins.contracts import PluginFactory
from fleetops.plugins.registry import PluginRegistry


def assert_factory_is_side_effect_free(factory: PluginFactory) -> None:
    """Exercise only descriptor/config metadata, never module construction."""
    descriptor = factory.descriptor
    assert descriptor.plugin_id
    assert factory.config_model.model_config.get("extra") == "forbid"


def assert_frozen_plugin_registry(registry: PluginRegistry) -> None:
    assert registry.state == "frozen"
    names = [tool.name for _, tool in registry.tool_contributions]
    assert len(names) == len(set(names))
