"""Concurrency-safe, process-local Session repository."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
from typing import Generic, TypeVar

from fleetops.application.ports.session_repository import (
    SessionRecord,
    SessionStatus,
)


StateT = TypeVar("StateT")


class DuplicateSessionError(ValueError):
    """Raised when a generated Session id already exists."""


class InMemorySessionRepository(Generic[StateT]):
    """A single-process CAS repository; all returned values are defensive copies."""

    def __init__(
        self,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._records: dict[str, SessionRecord[StateT]] = {}
        self._lock = asyncio.Lock()
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    async def create(self, record: SessionRecord[StateT]) -> None:
        async with self._lock:
            if record.session_id in self._records:
                raise DuplicateSessionError("session id already exists")
            self._records[record.session_id] = deepcopy(record)

    async def get(self, session_id: str) -> SessionRecord[StateT] | None:
        async with self._lock:
            current = self._records.get(session_id)
            if current is None:
                return None
            current = self._expire_if_idle(current)
            self._records[session_id] = current
            return deepcopy(current)

    async def compare_and_set(
        self,
        record: SessionRecord[StateT],
        *,
        expected_revision: int,
    ) -> bool:
        if record.revision != expected_revision + 1:
            raise ValueError("CAS must increment the session revision exactly once")
        async with self._lock:
            current = self._records.get(record.session_id)
            if current is None:
                return False
            current = self._expire_if_idle(current)
            self._records[record.session_id] = current
            if current.revision != expected_revision:
                return False
            self._validate_stable_snapshot(current, record)
            self._records[record.session_id] = deepcopy(record)
            return True

    async def delete(self, session_id: str) -> None:
        async with self._lock:
            self._records.pop(session_id, None)

    async def claim_expired(
        self, now: datetime, *, limit: int = 100
    ) -> tuple[SessionRecord[StateT], ...]:
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("session expiry claim time must be aware")
        if limit <= 0:
            raise ValueError("session expiry claim limit must be positive")
        claimed: list[SessionRecord[StateT]] = []
        actual_now = now.astimezone(timezone.utc)
        async with self._lock:
            for session_id, record in tuple(self._records.items()):
                if len(claimed) >= limit:
                    break
                if (
                    record.status
                    in {
                        SessionStatus.OPEN,
                        SessionStatus.AWAITING_USER_INPUT,
                        SessionStatus.AWAITING_APPROVAL,
                    }
                    and actual_now >= record.expires_at
                ):
                    expired = replace(
                        record,
                        status=SessionStatus.EXPIRED,
                        revision=record.revision + 1,
                        updated_at=actual_now,
                        expires_at=actual_now,
                    )
                    self._records[session_id] = expired
                    claimed.append(deepcopy(expired))
        return tuple(claimed)

    def _expire_if_idle(
        self, record: SessionRecord[StateT]
    ) -> SessionRecord[StateT]:
        now = self._clock()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("session repository clock must return an aware datetime")
        now = now.astimezone(timezone.utc)
        if (
            record.status in {
                SessionStatus.OPEN,
                SessionStatus.AWAITING_USER_INPUT,
                SessionStatus.AWAITING_APPROVAL,
            }
            and now >= record.expires_at
        ):
            return replace(
                record,
                status=SessionStatus.EXPIRED,
                revision=record.revision + 1,
                updated_at=now,
                expires_at=now,
            )
        return record

    @staticmethod
    def _validate_stable_snapshot(
        current: SessionRecord[StateT],
        replacement: SessionRecord[StateT],
    ) -> None:
        stable_current = (
            current.session_id,
            current.actor_id,
            current.environment_id,
            current.agent_id,
            current.agent_version,
            current.workflow_id,
            current.workflow_version,
            current.prompt_version,
            current.model_id,
            current.tool_names,
            current.policy_version,
            current.created_at,
        )
        stable_replacement = (
            replacement.session_id,
            replacement.actor_id,
            replacement.environment_id,
            replacement.agent_id,
            replacement.agent_version,
            replacement.workflow_id,
            replacement.workflow_version,
            replacement.prompt_version,
            replacement.model_id,
            replacement.tool_names,
            replacement.policy_version,
            replacement.created_at,
        )
        if stable_current != stable_replacement:
            raise ValueError("session identity and runtime snapshot are immutable")
        if replacement.run_ids[: len(current.run_ids)] != current.run_ids:
            raise ValueError("session run_ids must be append-only")
        if replacement.updated_at < current.updated_at:
            raise ValueError("session updated_at must not move backwards")
        current_usage = current.usage
        replacement_usage = replacement.usage
        if any(
            replacement_value < current_value
            for replacement_value, current_value in (
                (replacement_usage.total_runs, current_usage.total_runs),
                (replacement_usage.total_llm_calls, current_usage.total_llm_calls),
                (replacement_usage.total_tool_calls, current_usage.total_tool_calls),
                (replacement_usage.total_tokens, current_usage.total_tokens),
            )
        ):
            raise ValueError("session usage must be monotonic")
        if current.status in {SessionStatus.CLOSED, SessionStatus.EXPIRED} and (
            replacement.status is not current.status
        ):
            raise ValueError("terminal session status cannot be reopened")
