"""Generic in-process Session repository contracts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Generic, Protocol, TypeVar


StateT = TypeVar("StateT")


class SessionStatus(StrEnum):
    OPEN = "open"
    RUNNING = "running"
    AWAITING_USER_INPUT = "awaiting_user_input"
    AWAITING_APPROVAL = "awaiting_approval"
    FAILED = "failed"
    CLOSED = "closed"
    EXPIRED = "expired"


def _require_utc(value: datetime, field_name: str) -> None:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError(f"{field_name} must be UTC aware")


@dataclass(frozen=True, slots=True)
class SessionUsage:
    total_runs: int = 0
    total_llm_calls: int = 0
    total_tool_calls: int = 0
    total_tokens: int = 0

    def __post_init__(self) -> None:
        if any(
            value < 0
            for value in (
                self.total_runs,
                self.total_llm_calls,
                self.total_tool_calls,
                self.total_tokens,
            )
        ):
            raise ValueError("session usage values must not be negative")


@dataclass(frozen=True, slots=True)
class SessionRecord(Generic[StateT]):
    session_id: str
    actor_id: str
    environment_id: str
    agent_id: str
    agent_version: str
    workflow_id: str
    workflow_version: str
    prompt_version: str
    model_id: str
    tool_names: tuple[str, ...]
    policy_version: str
    state: StateT | None
    status: SessionStatus
    revision: int
    run_ids: tuple[str, ...]
    created_at: datetime
    updated_at: datetime
    expires_at: datetime
    usage: SessionUsage

    def __post_init__(self) -> None:
        scalar_values = (
            self.session_id,
            self.actor_id,
            self.environment_id,
            self.agent_id,
            self.agent_version,
            self.workflow_id,
            self.workflow_version,
            self.prompt_version,
            self.model_id,
            self.policy_version,
        )
        if not all(value.strip() for value in scalar_values):
            raise ValueError("session identity and snapshot fields must not be blank")
        if self.revision < 1:
            raise ValueError("session revision must start at 1")
        if self.tool_names != tuple(sorted(self.tool_names)):
            raise ValueError("session tool_names must be sorted")
        if len(set(self.tool_names)) != len(self.tool_names):
            raise ValueError("session tool_names must be unique")
        if len(set(self.run_ids)) != len(self.run_ids):
            raise ValueError("session run_ids must be unique")
        if any(not run_id.strip() for run_id in self.run_ids):
            raise ValueError("session run_ids must not be blank")
        for field_name, value in (
            ("created_at", self.created_at),
            ("updated_at", self.updated_at),
            ("expires_at", self.expires_at),
        ):
            _require_utc(value, field_name)
        if self.updated_at < self.created_at:
            raise ValueError("session updated_at must not precede created_at")
        if self.expires_at < self.updated_at:
            raise ValueError("session expires_at must not precede updated_at")
        if self.state is None and self.status not in {
            SessionStatus.RUNNING,
            SessionStatus.FAILED,
        }:
            raise ValueError("state may be missing only when the first run cannot finish")


class SessionRepository(Protocol[StateT]):
    async def create(self, record: SessionRecord[StateT]) -> None: ...

    async def get(self, session_id: str) -> SessionRecord[StateT] | None: ...

    async def compare_and_set(
        self,
        record: SessionRecord[StateT],
        *,
        expected_revision: int,
    ) -> bool: ...

    async def delete(self, session_id: str) -> None: ...

    async def claim_expired(
        self, now: datetime, *, limit: int = 100
    ) -> tuple[SessionRecord[StateT], ...]: ...
