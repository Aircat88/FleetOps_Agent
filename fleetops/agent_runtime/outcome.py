"""Run outcomes shared by AgentLoop and the optional workflow runner."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Generic, TypeVar

from fleetops.agent_runtime.budgets import BudgetSnapshot


StateT = TypeVar("StateT")


class RunStatus(StrEnum):
    COMPLETED = "completed"
    FAILED = "failed"
    BUDGET_EXCEEDED = "budget_exceeded"
    DEADLINE_INSUFFICIENT = "deadline_insufficient"
    MODEL_RETRY_EXHAUSTED = "model_retry_exhausted"
    MODEL_REQUEST_REJECTED = "model_request_rejected"


@dataclass(frozen=True, slots=True)
class RunOutcome(Generic[StateT]):
    status: RunStatus
    state: StateT
    last_node: str | None
    error_code: str | None
    error_message: str | None
    budget: BudgetSnapshot


class RuntimeConfigurationError(ValueError):
    """Raised before run_started when frozen runtime inputs disagree."""
