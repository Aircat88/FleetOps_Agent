"""Workflow values shared by definitions and the runner."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Generic, TypeVar

from fleetops.agent_runtime.budgets import BudgetSnapshot
from fleetops.agent_runtime.events import JSONValue

StateT = TypeVar("StateT")
END = "__end__"


class RunStatus(StrEnum):
    COMPLETED = "completed"
    FAILED = "failed"
    BUDGET_EXCEEDED = "budget_exceeded"
    DEADLINE_INSUFFICIENT = "deadline_insufficient"
    MODEL_RETRY_EXHAUSTED = "model_retry_exhausted"
    MODEL_REQUEST_REJECTED = "model_request_rejected"


@dataclass(frozen=True, slots=True)
class NodeResult(Generic[StateT]):
    state: StateT
    route: str
    metadata: Mapping[str, JSONValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.route:
            raise ValueError("node route must not be empty")


@dataclass(frozen=True, slots=True)
class RunOutcome(Generic[StateT]):
    status: RunStatus
    state: StateT
    last_node: str | None
    error_code: str | None
    error_message: str | None
    budget: BudgetSnapshot


class UnknownRouteError(Exception):
    def __init__(self, node_name: str, route: str) -> None:
        self.node_name = node_name
        self.route = route
        super().__init__(f"Unknown route '{route}' from node '{node_name}'")


class RuntimeConfigurationError(ValueError):
    """Raised before run_started when frozen runtime inputs disagree."""
