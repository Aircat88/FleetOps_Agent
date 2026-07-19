"""Safe, provider-neutral LLM errors."""

from dataclasses import dataclass
from enum import StrEnum


class LLMErrorCategory(StrEnum):
    TIMEOUT = "timeout"
    CONNECTION = "connection"
    RATE_LIMIT = "rate_limit"
    QUOTA = "quota"
    AUTHENTICATION = "authentication"
    INVALID_REQUEST = "invalid_request"
    PROVIDER_ERROR = "provider_error"


@dataclass(frozen=True, slots=True)
class LLMErrorInfo:
    category: LLMErrorCategory
    safe_message: str
    retryable: bool
    status_code: int | None = None
    provider_code: str | None = None
    retry_after_seconds: float | None = None


class LLMCallError(Exception):
    def __init__(self, info: LLMErrorInfo) -> None:
        super().__init__(info.safe_message)
        self.info = info

    def __str__(self) -> str:
        return self.info.safe_message

