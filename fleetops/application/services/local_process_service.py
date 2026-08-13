"""Application-owned local process resources and lifecycle settlement."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from secrets import token_urlsafe

from fleetops.application.ports.audit import AuditPort, LocalProcessAuditRecord
from fleetops.application.ports.local_execution import (
    FrozenLocalExecution,
    LocalExecutionAction,
    LocalExecutionHealthIssue,
    LocalExecutionPort,
    LocalExecutionSettingsSnapshot,
    LocalProcessDriverPort,
    LocalProcessHandle,
    LocalProcessLaunch,
    LocalProcessObservation,
    LocalProcessStatus,
    LocalRetentionScope,
    LocalRunCleanupReason,
    verify_local_execution_digest,
    local_actual_effect,
)


@dataclass(slots=True)
class _ManagedLocalProcess:
    handle: LocalProcessHandle
    driver_id: str
    status: LocalProcessStatus
    execution_digest: str
    settings_digest: str
    concurrent_read: bool
    lifecycle_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class LocalExecutionService(LocalExecutionPort):
    """Own process identity and Session/Run retention above the OS driver."""

    def __init__(
        self,
        driver: LocalProcessDriverPort,
        settings: LocalExecutionSettingsSnapshot,
        audit: AuditPort,
    ) -> None:
        self._driver = driver
        self._settings = settings
        self._audit = audit
        self._processes: dict[str, _ManagedLocalProcess] = {}
        self._starting_sessions: dict[str, tuple[bool, ...]] = {}
        self._lock = asyncio.Lock()
        self._pending_audit_finalizations: dict[
            tuple[str, str], LocalProcessAuditRecord
        ] = {}

    async def start(
        self, execution: FrozenLocalExecution
    ) -> LocalProcessObservation:
        self._validate_execution(execution, LocalExecutionAction.START)
        process_id = f"proc-{token_urlsafe(18)}"
        await self._append_audit(
            self._audit_record(
                execution,
                process_id=process_id,
                event="local_process_starting",
            ),
            required=True,
        )
        concurrent_read = local_actual_effect(execution) == "read"
        async with self._lock:
            starting = self._starting_sessions.get(execution.session_id, ())
            active = tuple(
                item for item in self._processes.values()
                if item.handle.session_id == execution.session_id
                and item.status is LocalProcessStatus.RUNNING
            )
            session_busy = (
                (starting or active)
                and not (
                    concurrent_read
                    and all(starting)
                    and all(item.concurrent_read for item in active)
                )
            )
            if not session_busy:
                self._starting_sessions[execution.session_id] = (
                    *starting, concurrent_read
                )
        if session_busy:
            await self._append_audit(
                self._audit_record(
                    execution,
                    process_id=process_id,
                    event="local_process_failed",
                    error_code="local_process_session_busy",
                ),
                required=False,
            )
            raise ValueError("a Session may have only one active local process")
        try:
            driver_handle, observation = await self._driver.start(
                LocalProcessLaunch(
                    command=execution.original_command,
                    canonical_cwd=execution.canonical_cwd,
                    settings=execution.settings,
                )
            )
        except asyncio.CancelledError:
            await self._append_audit(
                self._audit_record(
                    execution,
                    process_id=process_id,
                    event="local_process_failed",
                    error_code="local_process_start_cancelled",
                ),
                required=False,
            )
            raise
        except Exception:
            await self._append_audit(
                self._audit_record(
                    execution,
                    process_id=process_id,
                    event="local_process_failed",
                    error_code="local_process_start_failed",
                ),
                required=False,
            )
            raise
        finally:
            async with self._lock:
                starting = self._starting_sessions.get(execution.session_id, ())
                if starting:
                    remaining = starting[1:]
                    if remaining:
                        self._starting_sessions[execution.session_id] = remaining
                    else:
                        self._starting_sessions.pop(execution.session_id, None)
        handle = LocalProcessHandle(
            process_id=process_id,
            pid=driver_handle.pid,
            started_at_ms=driver_handle.started_at_ms,
            session_id=execution.session_id,
            source_run_id=execution.source_run_id,
            source_call_id=execution.source_call_id,
            retention_scope=execution.retention_scope,
        )
        managed = _ManagedLocalProcess(
            handle=handle,
            driver_id=driver_handle.driver_id,
            status=observation.status,
            execution_digest=execution.execution_digest,
            settings_digest=execution.settings.digest,
            concurrent_read=concurrent_read,
        )
        async with self._lock:
            self._processes[handle.process_id] = managed
        await self._append_audit(
            self._audit_record(
                execution,
                process_id=process_id,
                pid=handle.pid,
                event="local_process_started",
                final_status=observation.status.value,
            ),
            required=False,
        )
        return self._project(managed, observation)

    async def observe(
        self, execution: FrozenLocalExecution
    ) -> LocalProcessObservation:
        self._validate_execution(execution, LocalExecutionAction.OBSERVE)
        managed = self._owned_process(execution.process_id, execution.session_id)
        if managed is None:
            return self._unavailable(execution.process_id)
        async with managed.lifecycle_lock:
            observation = await self._driver.observe(managed.driver_id)
            previous = managed.status
            managed.status = observation.status
            if previous is LocalProcessStatus.RUNNING:
                await self._append_audit(
                    self._audit_record(
                        execution,
                        process_id=managed.handle.process_id,
                        pid=managed.handle.pid,
                        event="local_process_observed",
                        previous_status=previous.value,
                        final_status=observation.status.value,
                        error_code=observation.reason_code
                        if observation.status is LocalProcessStatus.ERROR
                        else None,
                    ),
                    required=False,
                )
        return self._project(managed, observation)

    async def kill(
        self, execution: FrozenLocalExecution
    ) -> LocalProcessObservation:
        self._validate_execution(execution, LocalExecutionAction.KILL)
        managed = self._owned_process(execution.process_id, execution.session_id)
        if managed is None:
            return self._unavailable(execution.process_id)
        async with managed.lifecycle_lock:
            previous = managed.status
            observation = await self._driver.kill(
                managed.driver_id, "agent_requested"
            )
            managed.status = observation.status
            if previous is LocalProcessStatus.RUNNING:
                await self._append_audit(
                    self._audit_record(
                        execution,
                        process_id=managed.handle.process_id,
                        pid=managed.handle.pid,
                        event="local_process_killed",
                        previous_status=previous.value,
                        final_status=observation.status.value,
                        settlement_reason=observation.reason_code
                        or "agent_requested",
                    ),
                    required=False,
                )
        return self._project(managed, observation)

    async def active_processes(
        self, session_id: str
    ) -> tuple[LocalProcessHandle, ...]:
        async with self._lock:
            return tuple(
                item.handle
                for item in self._processes.values()
                if item.handle.session_id == session_id
                and item.status is LocalProcessStatus.RUNNING
            )

    async def cleanup_run(
        self,
        session_id: str,
        run_id: str,
        reason: LocalRunCleanupReason = LocalRunCleanupReason.CANCELLED,
    ) -> None:
        await self._settle(
            lambda item: item.handle.session_id == session_id
            and item.handle.source_run_id == run_id
            and item.handle.retention_scope is LocalRetentionScope.RUN,
            reason.value,
        )

    async def cleanup_session(
        self, session_id: str, reason: str = "session_closed"
    ) -> None:
        await self._settle(
            lambda item: item.handle.session_id == session_id,
            reason,
        )

    async def cleanup_all(self) -> None:
        await self._settle(lambda item: True, "application_shutdown")
        await self._driver.cleanup_all()
        async with self._lock:
            self._processes.clear()

    async def _settle(self, predicate, reason: str) -> None:
        async with self._lock:
            selected = tuple(
                item for item in self._processes.values() if predicate(item)
            )
        for managed in selected:
            async with managed.lifecycle_lock:
                if managed.status is not LocalProcessStatus.RUNNING:
                    continue
                previous = managed.status
                observation = await self._driver.kill(managed.driver_id, reason)
                managed.status = observation.status
                record = LocalProcessAuditRecord(
                    event="local_process_settled",
                    occurred_at=datetime.now(timezone.utc),
                    process_id=managed.handle.process_id,
                    pid=managed.handle.pid,
                    session_id=managed.handle.session_id,
                    source_run_id=managed.handle.source_run_id,
                    source_call_id=managed.handle.source_call_id,
                    previous_status=previous.value,
                    final_status=observation.status.value,
                    settlement_reason=observation.reason_code or reason,
                    execution_digest=managed.execution_digest,
                    settings_digest=managed.settings_digest,
                )
                await self._append_audit(record, required=False)

    async def health_issues(self) -> tuple[LocalExecutionHealthIssue, ...]:
        async with self._lock:
            return tuple(
                LocalExecutionHealthIssue(
                    process_id=record.process_id,
                    audit_event=record.event,
                )
                for record in self._pending_audit_finalizations.values()
            )

    async def retry_audit_finalizations(
        self,
    ) -> tuple[LocalExecutionHealthIssue, ...]:
        async with self._lock:
            pending = tuple(self._pending_audit_finalizations.items())
        for key, record in pending:
            try:
                await self._audit.append(record)
            except asyncio.CancelledError:
                raise
            except Exception:
                continue
            async with self._lock:
                if self._pending_audit_finalizations.get(key) == record:
                    self._pending_audit_finalizations.pop(key, None)
        return await self.health_issues()

    def _owned_process(
        self, process_id: str | None, session_id: str
    ) -> _ManagedLocalProcess | None:
        if process_id is None:
            return None
        managed = self._processes.get(process_id)
        if managed is None or managed.handle.session_id != session_id:
            return None
        return managed

    def _validate_execution(
        self, execution: FrozenLocalExecution, expected: LocalExecutionAction
    ) -> None:
        if execution.action is not expected:
            raise ValueError("local execution action does not match operation")
        if not verify_local_execution_digest(execution):
            raise ValueError("local execution digest does not match")
        if execution.settings != self._settings:
            raise ValueError("local execution settings do not match service settings")
        if execution.executor_version != self._driver.executor_version:
            raise ValueError("local execution executor version does not match")

    def _audit_record(
        self,
        execution: FrozenLocalExecution,
        *,
        process_id: str,
        event: str,
        pid: int | None = None,
        previous_status: str | None = None,
        final_status: str | None = None,
        settlement_reason: str | None = None,
        error_code: str | None = None,
    ) -> LocalProcessAuditRecord:
        return LocalProcessAuditRecord(
            event=event,
            occurred_at=datetime.now(timezone.utc),
            process_id=process_id,
            pid=pid,
            session_id=execution.session_id,
            source_run_id=execution.source_run_id,
            source_call_id=execution.source_call_id,
            operation_call_id=execution.source_call_id,
            previous_status=previous_status,
            final_status=final_status,
            settlement_reason=settlement_reason,
            error_code=error_code,
            execution_digest=execution.execution_digest,
            settings_digest=execution.settings.digest,
        )

    async def _append_audit(
        self, record: LocalProcessAuditRecord, *, required: bool
    ) -> None:
        try:
            await self._audit.append(record)
        except asyncio.CancelledError:
            raise
        except Exception:
            if required:
                raise
            async with self._lock:
                self._pending_audit_finalizations[
                    (record.process_id, record.event)
                ] = record

    @staticmethod
    def _project(
        managed: _ManagedLocalProcess,
        observation: LocalProcessObservation,
    ) -> LocalProcessObservation:
        return observation.model_copy(
            update={
                "process_id": managed.handle.process_id,
                "pid": managed.handle.pid,
            }
        )

    @staticmethod
    def _unavailable(process_id: str | None) -> LocalProcessObservation:
        return LocalProcessObservation(
            status=LocalProcessStatus.ERROR,
            process_id=process_id,
            stderr="process is not available for this session",
            reason_code="local_process_unavailable",
        )
