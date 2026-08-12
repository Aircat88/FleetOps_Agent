"""Verification contracts and authoritative facts for prepared actions."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator


class VerificationDisposition(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    UNAVAILABLE = "unavailable"


class VerificationContract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    contract_id: str = Field(min_length=1)
    required: bool
    owner: Literal["tool", "model"]
    method: str = Field(min_length=1)
    target_refs: tuple[str, ...]
    success_criteria: Mapping[str, JsonValue]
    unavailable_policy: Literal["disclose", "block"]


class VerificationFact(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    fact_id: str = Field(min_length=1)
    contract_id: str = Field(min_length=1)
    prepared_action_id: str = Field(min_length=1)
    prepared_action_hash: str = Field(min_length=64, max_length=64)
    source_call_id: str = Field(min_length=1)
    disposition: VerificationDisposition
    observed_at: datetime
    evidence_refs: tuple[str, ...]
    safe_summary: str = Field(min_length=1)

    @field_validator("observed_at")
    @classmethod
    def require_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("verification timestamp must be UTC aware")
        return value
