"""Explicit, trusted in-process capability modules."""

from fleetops.plugins.contracts import (
    ModelInstruction,
    PluginContribution,
    PluginDescriptor,
    PluginHealth,
    PluginLimits,
    PluginSnapshot,
    ServiceBinding,
    ServiceKey,
)
from fleetops.plugins.registry import PluginRegistry

__all__ = [
    "ModelInstruction", "PluginContribution", "PluginDescriptor", "PluginHealth",
    "PluginRegistry", "PluginSnapshot", "PluginLimits", "ServiceBinding", "ServiceKey",
]
