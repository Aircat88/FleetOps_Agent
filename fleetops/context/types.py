"""Immutable context packets and selection results."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum


class ContextKind(StrEnum):
    INSTRUCTION = "instruction"
    TASK = "task"
    INVENTORY = "inventory"
    EVIDENCE = "evidence"
    HISTORY = "history"
    KNOWLEDGE = "knowledge"


class TrustLevel(StrEnum):
    TRUSTED = "trusted"
    UNTRUSTED = "untrusted"


class Sensitivity(StrEnum):
    PUBLIC = "public"
    INTERNAL = "internal"
    RESTRICTED = "restricted"


@dataclass(frozen=True, slots=True)
class ContextPacket:
    packet_id: str
    kind: ContextKind
    content: str
    priority: int
    required: bool
    trust: TrustLevel
    sensitivity: Sensitivity
    source_id: str
    source_version: str | None
    occurred_at: datetime | None
    entity_ids: tuple[str, ...]
    evidence_ref: str | None
    estimated_tokens: int
    truncatable: bool

    def __post_init__(self) -> None:
        if not self.packet_id or not self.source_id:
            raise ValueError("context packet identifiers must not be empty")
        if not self.content:
            raise ValueError("context packet content must not be empty")
        if self.estimated_tokens <= 0:
            raise ValueError("estimated_tokens must be positive")
        if self.occurred_at is not None and (
            self.occurred_at.tzinfo is None
            or self.occurred_at.utcoffset() != timedelta(0)
        ):
            raise ValueError("occurred_at must be UTC aware")


@dataclass(frozen=True, slots=True)
class DroppedContextPacket:
    packet_id: str
    reason_code: str


@dataclass(frozen=True, slots=True)
class ContextSelectionResult:
    selected: tuple[ContextPacket, ...]
    dropped: tuple[DroppedContextPacket, ...]
    structured_text: str
    estimated_tokens: int


class ContextAccessError(ValueError):
    pass


class ContextBudgetError(ValueError):
    pass
