"""Frozen set of nodes and legal deterministic routes."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Generic, TypeVar

from fleetops.agent_runtime.workflow.node import WorkflowNode
from fleetops.agent_runtime.workflow.types import END

StateT = TypeVar("StateT")


@dataclass(frozen=True, slots=True)
class WorkflowDefinition(Generic[StateT]):
    workflow_id: str
    version: str
    entry_node: str
    nodes: Mapping[str, WorkflowNode[StateT]]
    routes: Mapping[tuple[str, str], str]

    def __post_init__(self) -> None:
        nodes = dict(self.nodes)
        routes = dict(self.routes)
        if not self.workflow_id or not self.version:
            raise ValueError("workflow identity must not be empty")
        if not self.entry_node or self.entry_node not in nodes:
            raise ValueError("workflow entry node is not registered")
        if END in nodes or any(not name for name in nodes):
            raise ValueError("invalid workflow node name")
        for (source, route), target in routes.items():
            if source not in nodes:
                raise ValueError(f"route source is not registered: {source}")
            if not route:
                raise ValueError("route name must not be empty")
            if target != END and target not in nodes:
                raise ValueError(f"route target is not registered: {target}")
        object.__setattr__(self, "nodes", MappingProxyType(nodes))
        object.__setattr__(self, "routes", MappingProxyType(routes))

