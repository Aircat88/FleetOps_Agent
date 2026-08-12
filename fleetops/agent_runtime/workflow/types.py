"""Workflow values shared by definitions and the runner."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Generic, TypeVar

from fleetops.agent_runtime.events import JSONValue
from fleetops.agent_runtime.outcome import (
    RunOutcome,
    RunStatus,
    RuntimeConfigurationError,
)

StateT = TypeVar("StateT")
END = "__end__"


@dataclass(frozen=True, slots=True)
class NodeResult(Generic[StateT]):
    state: StateT
    route: str
    metadata: Mapping[str, JSONValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.route:
            raise ValueError("node route must not be empty")


class UnknownRouteError(Exception):
    def __init__(self, node_name: str, route: str) -> None:
        self.node_name = node_name
        self.route = route
        super().__init__(f"Unknown route '{route}' from node '{node_name}'")

