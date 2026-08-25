"""Per-run deterministic budget accounting."""

from collections.abc import Callable
from dataclasses import dataclass
import time


@dataclass(frozen=True, slots=True)
class BudgetLimits:
    max_steps: int = 64
    max_llm_calls: int = 64
    max_tool_calls: int = 30
    max_wall_seconds: float = 120.0
    max_tokens: int | None = None

    def __post_init__(self) -> None:
        values = (
            self.max_steps,
            self.max_llm_calls,
            self.max_tool_calls,
            self.max_wall_seconds,
        )
        if any(value <= 0 for value in values):
            raise ValueError("budget limits must be positive")
        if self.max_tokens is not None and self.max_tokens <= 0:
            raise ValueError("max_tokens must be positive or None")


@dataclass(frozen=True, slots=True)
class BudgetSnapshot:
    steps: int
    llm_calls: int
    tool_calls: int
    tokens: int
    elapsed_seconds: float
    limits: BudgetLimits


class BudgetExceeded(Exception):
    def __init__(self, dimension: str, limit: int | float, used: int | float) -> None:
        self.dimension = dimension
        self.limit = limit
        self.used = used
        super().__init__(f"Budget exceeded: {dimension}")


class DeadlineInsufficient(Exception):
    """Raised before an LLM call that cannot leave deterministic finalization time."""


class ModelRetryExhausted(Exception):
    """Raised when provider retries end without a model response."""


class ModelRequestRejected(Exception):
    """Raised when a non-retryable model request is rejected by the provider."""

    _ERROR_CODES = {
        "quota": "model_quota_exhausted",
        "authentication": "model_authentication_failed",
    }

    def __init__(
        self, safe_message: str, *, category: str, provider_code: str | None = None,
        error_code: str | None = None,
    ) -> None:
        self.safe_message = safe_message
        self.category = category
        self.provider_code = provider_code
        self.error_code = error_code or self._ERROR_CODES.get(category, "model_request_rejected")
        super().__init__(safe_message)


class BudgetTracker:
    def __init__(
        self,
        limits: BudgetLimits,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.limits = limits
        self._clock = clock
        self.started_monotonic = clock()
        self.steps = 0
        self.llm_calls = 0
        self.tool_calls = 0
        self.tokens = 0

    def _consume(self, attribute: str, count: int, limit: int, dimension: str) -> None:
        if count <= 0:
            raise ValueError("budget consumption count must be positive")
        used = getattr(self, attribute)
        next_value = used + count
        if next_value > limit:
            raise BudgetExceeded(dimension, limit, used)
        setattr(self, attribute, next_value)

    def check_wall_time(self) -> None:
        elapsed = self._clock() - self.started_monotonic
        if elapsed >= self.limits.max_wall_seconds:
            raise BudgetExceeded(
                "wall_seconds", self.limits.max_wall_seconds, elapsed
            )

    def remaining_wall_seconds(self) -> float:
        self.check_wall_time()
        elapsed = self._clock() - self.started_monotonic
        return max(0.0, self.limits.max_wall_seconds - elapsed)

    def consume_step(self, count: int = 1) -> None:
        self._consume("steps", count, self.limits.max_steps, "steps")

    def consume_llm_call(self, count: int = 1) -> None:
        self._consume("llm_calls", count, self.limits.max_llm_calls, "llm_calls")

    def consume_tool_call(self, count: int = 1) -> None:
        self._consume("tool_calls", count, self.limits.max_tool_calls, "tool_calls")

    def add_tokens(self, count: int) -> None:
        if count < 0:
            raise ValueError("token count must not be negative")
        self.tokens += count
        limit = self.limits.max_tokens
        if limit is not None and self.tokens > limit:
            raise BudgetExceeded("tokens", limit, self.tokens)

    def snapshot(self) -> BudgetSnapshot:
        elapsed = max(0.0, self._clock() - self.started_monotonic)
        return BudgetSnapshot(
            steps=self.steps,
            llm_calls=self.llm_calls,
            tool_calls=self.tool_calls,
            tokens=self.tokens,
            elapsed_seconds=elapsed,
            limits=self.limits,
        )
