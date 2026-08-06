"""Canonical sanitized Evidence boundary."""

from datetime import datetime, timedelta
from typing import Any, NewType, Protocol

from pydantic import BaseModel, ConfigDict, field_validator

EvidenceRef = NewType("EvidenceRef", str)


class EvidenceMetadata(BaseModel):
    model_config = ConfigDict(frozen=True)

    collected_at: datetime
    content_type: str
    truncated: bool

    @field_validator("collected_at")
    @classmethod
    def require_aware_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("evidence timestamp must be UTC aware")
        return value


class EvidenceTargetResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    target_id: str
    status: str
    data: dict[str, Any]
    error: dict[str, Any] | None = None


class EvidencePort(Protocol):
    async def save_tool_output(
        self,
        run_id: str,
        tool_name: str,
        target_ids: tuple[str, ...],
        sanitized_data: Any,
        sanitized_raw_output: str | None,
        sanitized_target_results: tuple[EvidenceTargetResult, ...],
        metadata: EvidenceMetadata,
    ) -> EvidenceRef: ...


class EvidenceReader(Protocol):
    async def load(self, reference: EvidenceRef) -> dict[str, object]: ...
