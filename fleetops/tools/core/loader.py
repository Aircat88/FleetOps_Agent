"""Name-only loader for explicitly allowed built-in Tool modules."""

from importlib import import_module
from types import ModuleType
from typing import Callable, cast

from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.registry import ToolRegistry
from fleetops.tools.core.types import validate_tool_name


class ToolLoadError(ValueError):
    pass


class ToolLoader:
    package_prefix = "fleetops.tools.builtin"

    def load(
        self,
        names: tuple[str, ...],
        dependencies: ToolDependencies,
        plugin_tools: tuple[tuple[str, FleetOpsTool], ...] = (),
        plugin_resolution_hashes: dict[str, str] | None = None,
    ) -> ToolRegistry:
        if len(set(names)) != len(names):
            raise ToolLoadError("Tool names must be unique")
        registry = ToolRegistry()
        for name in names:
            try:
                validate_tool_name(name)
                module = import_module(f"{self.package_prefix}.{name}")
                tool = self._create(module, dependencies)
                if tool.name != name:
                    raise ToolLoadError(
                        f"Tool factory name does not match configured name: {name}"
                    )
                registry.register(tool)
            except ToolLoadError:
                raise
            except Exception as exc:
                raise ToolLoadError(f"Could not load configured Tool: {name}") from exc
        for owner_plugin_id, tool in plugin_tools:
            registry.register(
                tool,
                owner_plugin_id=owner_plugin_id,
                owner_resolution_hash=(plugin_resolution_hashes or {}).get(owner_plugin_id, "plugin"),
            )
        return registry.freeze()

    @staticmethod
    def _create(module: ModuleType, dependencies: ToolDependencies) -> FleetOpsTool:
        factory = getattr(module, "create_tool", None)
        if not callable(factory):
            raise ToolLoadError("Tool module does not export create_tool()")
        tool = cast(Callable[[ToolDependencies], object], factory)(dependencies)
        if not isinstance(tool, FleetOpsTool):
            raise ToolLoadError("Tool factory did not return FleetOpsTool")
        return tool
