"""Provider-neutral retry decisions for side-effect-free LLM requests."""

from __future__ import annotations

from dataclasses import dataclass

from fleetops.llm.errors import LLMErrorCategory, LLMErrorInfo

_RETRYABLE_CATEGORIES = frozenset(
    {
        LLMErrorCategory.TIMEOUT,
        LLMErrorCategory.CONNECTION,
        LLMErrorCategory.RATE_LIMIT,
        LLMErrorCategory.PROVIDER_ERROR,
    }
)


@dataclass(frozen=True, slots=True)
class LLMRetryPolicy:
    """Bound retries without changing Provider adapters or Tool semantics."""

    retry_delays: tuple[float, ...] = (0.5, 1.5)
    max_retry_delay: float = 10.0

    def __post_init__(self) -> None:
        if any(delay < 0 for delay in self.retry_delays):
            raise ValueError("retry delays must not be negative")
        if self.max_retry_delay <= 0:
            raise ValueError("max retry delay must be positive")

    @property
    def max_retries(self) -> int:
        return len(self.retry_delays)

    def delay_for(self, error: LLMErrorInfo, retry_number: int) -> float | None:
        if retry_number <= 0:
            raise ValueError("retry_number must be positive")
        if retry_number > self.max_retries:
            return None
        if not error.retryable or error.category not in _RETRYABLE_CATEGORIES:
            return None
        configured = self.retry_delays[retry_number - 1]
        requested = error.retry_after_seconds
        delay = configured if requested is None else max(0.0, requested)
        return min(delay, self.max_retry_delay)
