"""Persistent, identity-bound user interaction lifecycle."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from secrets import token_urlsafe
from typing import Callable, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator


class InteractionKind(StrEnum):
    USER_INPUT = "user_input"
    APPROVAL = "approval"
    SCOPE_EXPANSION = "scope_expansion"


class InteractionStatus(StrEnum):
    PENDING = "pending"
    ANSWERED = "answered"
    APPROVED = "approved"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class InteractionIntent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["user_input", "scope_expansion"]
    prompt: str = Field(min_length=1)
    choices: tuple[Mapping[str, JsonValue], ...] = ()
    response_schema: Mapping[str, JsonValue]
    model_projection_fields: tuple[str, ...]


class InteractionRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    interaction_id: str = Field(min_length=1)
    interaction_version: str = Field(min_length=1)
    kind: InteractionKind
    status: InteractionStatus
    session_id: str = Field(min_length=1)
    root_user_message_id: str = Field(min_length=1)
    source_run_id: str = Field(min_length=1)
    source_call_id: str | None
    prepared_action_id: str | None
    prepared_action_hash: str | None
    requested_actor_id: str = Field(min_length=1)
    response_schema: Mapping[str, JsonValue]
    safe_payload: Mapping[str, JsonValue]
    created_at: datetime
    expires_at: datetime | None
    decided_at: datetime | None
    decided_by: str | None
    response: Mapping[str, JsonValue] | None
    record_revision: int = Field(ge=1)

    @field_validator("created_at", "expires_at", "decided_at")
    @classmethod
    def require_utc(cls, value: datetime | None) -> datetime | None:
        if value is not None and (value.tzinfo is None or value.utcoffset() != timedelta(0)):
            raise ValueError("interaction timestamps must be UTC aware")
        return value

    @model_validator(mode="after")
    def validate_binding(self) -> "InteractionRequest":
        if self.kind is InteractionKind.APPROVAL:
            if not self.prepared_action_id or not self.prepared_action_hash:
                raise ValueError("approval interaction requires a prepared-action binding")
        if (self.prepared_action_id is None) != (self.prepared_action_hash is None):
            raise ValueError("prepared-action ID and hash must be present together")
        return self


class InteractionConflict(RuntimeError):
    pass


class InteractionPersistence(Protocol):
    async def get_interaction(self, interaction_id: str) -> InteractionRequest | None: ...

    async def compare_and_set_interaction(
        self, replacement: InteractionRequest, *, expected_record_revision: int
    ) -> bool: ...


class InteractionService:
    """Resolve a pending interaction with one authoritative CAS."""

    version = "interaction-v1"

    def __init__(
        self,
        persistence: InteractionPersistence,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        id_factory: Callable[[], str] | None = None,
    ) -> None:
        self._persistence = persistence
        self._clock = clock
        self._id_factory = id_factory or (lambda: f"interaction-{token_urlsafe(18)}")

    def create(
        self,
        *,
        kind: InteractionKind,
        session_id: str,
        root_user_message_id: str,
        source_run_id: str,
        source_call_id: str | None,
        requested_actor_id: str,
        response_schema: Mapping[str, JsonValue],
        safe_payload: Mapping[str, JsonValue],
        prepared_action_id: str | None = None,
        prepared_action_hash: str | None = None,
        ttl: timedelta | None = timedelta(minutes=10),
    ) -> InteractionRequest:
        now = self._clock().astimezone(timezone.utc)
        return InteractionRequest(
            interaction_id=self._id_factory(), interaction_version=self.version,
            kind=kind, status=InteractionStatus.PENDING, session_id=session_id,
            root_user_message_id=root_user_message_id, source_run_id=source_run_id,
            source_call_id=source_call_id, prepared_action_id=prepared_action_id,
            prepared_action_hash=prepared_action_hash,
            requested_actor_id=requested_actor_id, response_schema=response_schema,
            safe_payload=safe_payload, created_at=now,
            expires_at=now + ttl if ttl is not None else None,
            decided_at=None, decided_by=None, response=None, record_revision=1,
        )

    async def reply(
        self,
        interaction_id: str,
        response: Mapping[str, JsonValue],
        *,
        expected_record_revision: int,
        actor_id: str,
        session_id: str,
        prepared_action_hash: str | None,
        now: datetime,
    ) -> InteractionRequest:
        current = await self._persistence.get_interaction(interaction_id)
        if current is None:
            raise InteractionConflict("interaction_not_found")
        if current.status is InteractionStatus.CANCELLED:
            raise InteractionConflict("interaction_cancelled")
        if current.status is not InteractionStatus.PENDING:
            raise InteractionConflict("interaction_already_decided")
        if current.record_revision != expected_record_revision:
            raise InteractionConflict("interaction_revision_conflict")
        if current.requested_actor_id != actor_id or current.session_id != session_id:
            raise InteractionConflict("interaction_scope_mismatch")
        if current.prepared_action_hash != prepared_action_hash:
            raise InteractionConflict("interaction_action_hash_mismatch")
        effective_now = now.astimezone(timezone.utc)
        allowed_decisions = tuple(
            current.response_schema.get("properties", {})
            .get("decision", {})
            .get("enum", ("approve_once", "approve_for_session", "reject"))
        )
        if (
            current.kind is InteractionKind.APPROVAL
            and response.get("decision") not in allowed_decisions
        ):
            raise InteractionConflict("interaction_response_invalid")
        if current.expires_at is not None and current.expires_at <= effective_now:
            status = InteractionStatus.EXPIRED
            decided_response = None
        else:
            status = (
                InteractionStatus.APPROVED
                if current.kind is InteractionKind.APPROVAL
                and response.get("decision") in {"approve_once", "approve_for_session"}
                else InteractionStatus.REJECTED
                if current.kind is InteractionKind.APPROVAL
                else InteractionStatus.ANSWERED
            )
            decided_response = response
        replacement = current.model_copy(
            update={
                "status": status,
                "decided_at": effective_now,
                "decided_by": actor_id,
                "response": decided_response,
                "record_revision": current.record_revision + 1,
            }
        )
        if not await self._persistence.compare_and_set_interaction(
            replacement, expected_record_revision=expected_record_revision
        ):
            raise InteractionConflict("interaction_concurrent_reply")
        return replacement
