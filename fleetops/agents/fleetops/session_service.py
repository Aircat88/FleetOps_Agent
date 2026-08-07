"""Process-local Session coordination above the stateless FleetOpsAgent."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
from secrets import token_urlsafe
from typing import Awaitable, Mapping, Protocol

from fleetops.agent_runtime.run_context import RunContext, RunSpec
from fleetops.agent_runtime.workflow.types import RunOutcome, RunStatus
from fleetops.agents.fleetops.agent import FleetOpsAgent
from fleetops.agents.fleetops.schemas import (
    FleetOpsRequest,
    FleetOpsResponse,
    FleetOpsResponseStatus,
)
from fleetops.agents.fleetops.session_schemas import (
    SessionErrorCode,
    SessionApprovalUpdate,
    SessionMetadata,
    SessionServiceError,
    SessionTurnResult,
)
from fleetops.agents.fleetops.state import FleetOpsAgentState
from fleetops.agents.fleetops.run_termination import project_run_termination
from fleetops.application.ports.audit import (
    AuditPort,
    SessionLifecycleAuditRecord,
    SessionRunAuditRecord,
)
from fleetops.application.ports.local_execution import (
    LocalExecutionPort,
    LocalRunCleanupReason,
)
from fleetops.application.ports.session_repository import (
    SessionRecord,
    SessionRepository,
    SessionStatus,
    SessionUsage,
)
from fleetops.application.services.action_plan_service import (
    ApprovalError,
    RemoteActionPlanSubject,
    StepApprovalStatus,
)


DEFAULT_SESSION_IDLE_TTL = timedelta(minutes=30)


class RunContextFactory(Protocol):
    def __call__(
        self, actor_id: str, spec: RunSpec, session_id: str, session_revision: int
    ) -> RunContext: ...


class SessionRunObserver(Protocol):
    async def observe_session_run(
        self, snapshot: Mapping[str, object]
    ) -> None: ...


class FleetOpsSessionService:
    def __init__(
        self,
        *,
        agent: FleetOpsAgent,
        repository: SessionRepository[FleetOpsAgentState],
        run_spec_factory: Callable[[str], RunSpec],
        context_factory: RunContextFactory,
        audit: AuditPort,
        idle_ttl: timedelta = DEFAULT_SESSION_IDLE_TTL,
        clock: Callable[[], datetime] | None = None,
        session_id_factory: Callable[[], str] | None = None,
        run_observer: SessionRunObserver | None = None,
        local_resources: LocalExecutionPort | None = None,
    ) -> None:
        if idle_ttl <= timedelta(0):
            raise ValueError("session idle TTL must be positive")
        self._agent = agent
        self._repository = repository
        self._run_spec_factory = run_spec_factory
        self._context_factory = context_factory
        self._audit = audit
        self._idle_ttl = idle_ttl
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._session_id_factory = session_id_factory or (
            lambda: f"s-{token_urlsafe(24)}"
        )
        self._run_observer = run_observer
        self._local_resources = local_resources
        self._expired_audited: set[str] = set()
        self._approval_update_lock = asyncio.Lock()
        self._lifecycle_lock = asyncio.Lock()
        self._accepting_turns = True
        self._active_runs: dict[asyncio.Task[object], RunContext] = {}

    async def stop_accepting(self) -> None:
        async with self._lifecycle_lock:
            self._accepting_turns = False

    async def cancel_active_runs(self) -> None:
        current = asyncio.current_task()
        while True:
            async with self._lifecycle_lock:
                active = tuple(
                    (task, context)
                    for task, context in self._active_runs.items()
                    if task is not current
                )
            if not active:
                return
            for task, context in active:
                context.cancellation.cancel()
                task.cancel()
            await asyncio.gather(
                *(task for task, _ in active),
                return_exceptions=True,
            )

    async def start_session(
        self,
        *,
        query: str,
        environment_id: str,
        actor_id: str,
        workspace_root: str | None = None,
    ) -> SessionTurnResult:
        self._require_accepting()
        self._require_nonblank(query, "query")
        self._require_nonblank(environment_id, "environment_id")
        self._require_nonblank(actor_id, "actor_id")
        spec = self._run_spec_factory(environment_id)
        now = self._now()
        record = SessionRecord[FleetOpsAgentState](
            session_id=self._new_session_id(),
            actor_id=actor_id,
            environment_id=environment_id,
            agent_id=spec.agent_id,
            agent_version=spec.agent_version,
            workflow_id=spec.workflow_id,
            workflow_version=spec.workflow_version,
            prompt_version=spec.prompt_version,
            model_id=spec.model_id,
            tool_names=spec.tool_names,
            policy_version=spec.policy_version,
            state=None,
            status=SessionStatus.RUNNING,
            revision=1,
            run_ids=(),
            created_at=now,
            updated_at=now,
            expires_at=now + self._idle_ttl,
            usage=SessionUsage(),
        )
        await self._repository.create(record)
        try:
            await self._audit_lifecycle("session_created", record)
        except Exception as exc:
            await self._mark_claim_failed(record)
            raise SessionServiceError(SessionErrorCode.RUN_FAILED) from exc

        try:
            context = self._context_factory(
                actor_id, spec, record.session_id, record.revision
            )
            context.workspace_root = workspace_root
            await self._attach_local_resources(context, record.session_id)
        except Exception as exc:
            await self._mark_claim_failed(record)
            raise SessionServiceError(SessionErrorCode.RUN_FAILED) from exc
        return await self._execute_claimed(
            record,
            context,
            self._agent.run(
                FleetOpsRequest(query=query, environment_id=environment_id),
                context,
            ),
        )

    async def submit_message(
        self,
        *,
        session_id: str,
        user_input: str,
        actor_id: str,
        expected_revision: int,
    ) -> SessionTurnResult:
        self._require_accepting()
        self._require_nonblank(session_id, "session_id")
        self._require_nonblank(user_input, "user_input")
        self._require_nonblank(actor_id, "actor_id")
        record = await self._require_record(session_id)
        await self._require_actor(record, actor_id)
        await self._require_submittable(record, expected_revision)
        if record.state is None:
            raise SessionServiceError(SessionErrorCode.STATE_MISSING)

        now = self._now()
        claimed = replace(
            record,
            status=SessionStatus.RUNNING,
            revision=record.revision + 1,
            updated_at=now,
            expires_at=now + self._idle_ttl,
        )
        claimed_ok = await self._repository.compare_and_set(
            claimed,
            expected_revision=record.revision,
        )
        if not claimed_ok:
            current = await self._require_record(session_id)
            await self._reject_stale(current, actor_id)

        spec = self._spec_from_record(claimed)
        try:
            context = self._context_factory(
                actor_id, spec, claimed.session_id, claimed.revision
            )
            context.workspace_root = record.state.workspace_root
            await self._attach_local_resources(context, record.session_id)
        except Exception as exc:
            await self._mark_claim_failed(claimed)
            raise SessionServiceError(SessionErrorCode.RUN_FAILED) from exc
        return await self._execute_claimed(
            claimed,
            context,
            self._agent.continue_turn(record.state, user_input, context),
        )

    async def approve_action(
        self,
        *,
        session_id: str,
        plan_id: str,
        action_plan_hash: str,
        actor_id: str,
        expected_revision: int,
    ) -> SessionTurnResult:
        """Approve one exact pending plan and start a deterministic Run B."""

        self._require_accepting()
        async with self._approval_update_lock:
            record = await self._require_approval_record(
                session_id=session_id,
                plan_id=plan_id,
                action_plan_hash=action_plan_hash,
                actor_id=actor_id,
                expected_revision=expected_revision,
            )
            assert record.state is not None
            request = record.state.awaiting_approval
            assert request is not None
            if isinstance(request.subject, RemoteActionPlanSubject):
                decisions = request.subject.step_approvals
                if any(
                    item.approval is StepApprovalStatus.PENDING
                    for item in decisions
                ) or not any(
                    item.approval is StepApprovalStatus.USER_APPROVED
                    for item in decisions
                ):
                    raise SessionServiceError(SessionErrorCode.APPROVAL_MISMATCH)
            now = self._now()
            claimed = replace(
                record,
                status=SessionStatus.RUNNING,
                revision=record.revision + 1,
                updated_at=now,
                expires_at=now + self._idle_ttl,
            )
            if not await self._repository.compare_and_set(
                claimed, expected_revision=record.revision
            ):
                current = await self._require_record(session_id)
                await self._reject_stale(current, actor_id)
            try:
                approval, authorization = await self._agent.runtime.tools.approve_plan(
                    request.plan,
                    actor_id=actor_id,
                    action_plan_hash=action_plan_hash,
                    session_revision=request.plan.session_revision,
                )
                await self._audit_lifecycle("action_plan_approved", claimed)
                spec = self._spec_from_record(claimed)
                context = self._context_factory(
                    actor_id, spec, claimed.session_id, claimed.revision
                )
                context.workspace_root = record.state.workspace_root
                await self._attach_local_resources(context, record.session_id)
            except ApprovalError as exc:
                await self._mark_claim_failed(claimed)
                raise SessionServiceError(SessionErrorCode.APPROVAL_MISMATCH) from exc
            except SessionServiceError:
                await self._mark_claim_failed(claimed)
                raise
            except Exception as exc:
                await self._mark_claim_failed(claimed)
                raise SessionServiceError(SessionErrorCode.RUN_FAILED) from exc
        return await self._execute_claimed(
            claimed,
            context,
            self._agent.resume_authorized_plan(
                record.state, approval, authorization, context
            ),
        )

    async def deny_action(
        self,
        *,
        session_id: str,
        plan_id: str,
        action_plan_hash: str,
        actor_id: str,
        expected_revision: int,
    ) -> SessionMetadata:
        """Deny one exact pending plan without treating chat text as approval."""

        self._require_accepting()
        async with self._approval_update_lock:
            record = await self._require_approval_record(
                session_id=session_id,
                plan_id=plan_id,
                action_plan_hash=action_plan_hash,
                actor_id=actor_id,
                expected_revision=expected_revision,
            )
            assert record.state is not None
            request = record.state.awaiting_approval
            assert request is not None
            try:
                await self._agent.runtime.tools.deny_plan(
                    request.plan,
                    actor_id=actor_id,
                    action_plan_hash=action_plan_hash,
                    session_revision=request.plan.session_revision,
                )
            except ApprovalError as exc:
                raise SessionServiceError(SessionErrorCode.APPROVAL_MISMATCH) from exc
            now = self._now()
            state = record.state.model_copy(
                update={
                    "awaiting_approval": None,
                    "response": FleetOpsResponse(
                        status=FleetOpsResponseStatus.ANSWERED,
                        answer="Action plan was denied.",
                        evidence_refs=record.state.evidence_refs,
                        capability_observations=record.state.capability_observations,
                    ),
                }
            )
            denied = replace(
                record,
                state=state,
                status=SessionStatus.OPEN,
                revision=record.revision + 1,
                updated_at=now,
                expires_at=now + self._idle_ttl,
            )
            if not await self._repository.compare_and_set(
                denied, expected_revision=record.revision
            ):
                current = await self._require_record(session_id)
                await self._reject_stale(current, actor_id)
            await self._audit_lifecycle("action_plan_denied", denied)
            return self._metadata(denied)

    async def decide_action_step(
        self,
        *,
        session_id: str,
        plan_id: str,
        action_plan_hash: str,
        step_id: str,
        approved: bool,
        actor_id: str,
        expected_revision: int,
    ) -> SessionApprovalUpdate:
        """Record one step decision while retaining the frozen plan."""

        self._require_accepting()
        self._require_nonblank(step_id, "step_id")
        async with self._approval_update_lock:
            record = await self._require_approval_record(
                session_id=session_id,
                plan_id=plan_id,
                action_plan_hash=action_plan_hash,
                actor_id=actor_id,
                expected_revision=expected_revision,
            )
            assert record.state is not None
            request = record.state.awaiting_approval
            assert request is not None
            try:
                subject = await self._agent.runtime.tools.decide_plan_step(
                    request.plan,
                    step_id=step_id,
                    approved=approved,
                    actor_id=actor_id,
                    action_plan_hash=action_plan_hash,
                    session_revision=request.plan.session_revision,
                )
            except ApprovalError as exc:
                raise SessionServiceError(SessionErrorCode.APPROVAL_MISMATCH) from exc
            updated_request = request.model_copy(update={"subject": subject})
            response = FleetOpsResponse(
                status=FleetOpsResponseStatus.NEEDS_APPROVAL,
                approval_request=updated_request,
                evidence_refs=record.state.evidence_refs,
                capability_observations=record.state.capability_observations,
            )
            state = record.state.model_copy(
                update={
                    "awaiting_approval": updated_request,
                    "response": response,
                }
            )
            now = self._now()
            updated = replace(
                record,
                state=state,
                revision=record.revision + 1,
                updated_at=now,
                expires_at=now + self._idle_ttl,
            )
            if not await self._repository.compare_and_set(
                updated, expected_revision=record.revision
            ):
                current = await self._require_record(session_id)
                await self._reject_stale(current, actor_id)
            await self._audit_lifecycle(
                "action_plan_step_approved" if approved else "action_plan_step_rejected",
                updated,
            )
            return SessionApprovalUpdate(
                session_id=session_id,
                revision=updated.revision,
                approval_request=updated_request,
            )

    async def set_workspace(
        self,
        *,
        session_id: str,
        workspace_root: str,
        actor_id: str,
        expected_revision: int,
    ) -> SessionMetadata:
        """Switch workspace and invalidate any plan frozen under the old root."""

        self._require_accepting()
        path = Path(workspace_root)
        if not path.is_absolute() or not path.is_dir():
            raise ValueError("workspace_root must be an existing absolute directory")
        resolved = str(path.resolve())
        async with self._approval_update_lock:
            record = await self._require_record(session_id)
            await self._require_actor(record, actor_id)
            if record.revision != expected_revision:
                await self._reject_stale(record, actor_id)
            if record.status is SessionStatus.RUNNING:
                raise SessionServiceError(SessionErrorCode.BUSY)
            if record.status in {SessionStatus.CLOSED, SessionStatus.EXPIRED, SessionStatus.FAILED}:
                raise SessionServiceError(SessionErrorCode.CLOSED)
            if record.state is None:
                raise SessionServiceError(SessionErrorCode.STATE_MISSING)
            pending = record.state.awaiting_approval
            if pending is not None:
                try:
                    await self._agent.runtime.tools.deny_plan(
                        pending.plan,
                        actor_id=actor_id,
                        action_plan_hash=pending.action_plan_hash,
                        session_revision=pending.plan.session_revision,
                    )
                except ApprovalError as exc:
                    raise SessionServiceError(SessionErrorCode.APPROVAL_MISMATCH) from exc
            response = FleetOpsResponse(
                status=FleetOpsResponseStatus.ANSWERED,
                answer=f"Workspace changed to {resolved}",
                evidence_refs=record.state.evidence_refs,
                capability_observations=record.state.capability_observations,
            )
            state = record.state.model_copy(
                update={
                    "workspace_root": resolved,
                    "awaiting_approval": None,
                    "response": response,
                }
            )
            now = self._now()
            updated = replace(
                record,
                state=state,
                status=SessionStatus.OPEN,
                revision=record.revision + 1,
                updated_at=now,
                expires_at=now + self._idle_ttl,
            )
            if not await self._repository.compare_and_set(
                updated, expected_revision=record.revision
            ):
                current = await self._require_record(session_id)
                await self._reject_stale(current, actor_id)
            await self._audit_lifecycle("workspace_changed", updated)
            return self._metadata(updated)

    async def get_session(
        self,
        *,
        session_id: str,
        actor_id: str,
    ) -> SessionMetadata:
        self._require_nonblank(session_id, "session_id")
        self._require_nonblank(actor_id, "actor_id")
        record = await self._require_record(session_id)
        await self._require_actor(record, actor_id)
        await self._audit_expired_once(record)
        return self._metadata(record)

    async def _require_approval_record(
        self,
        *,
        session_id: str,
        plan_id: str,
        action_plan_hash: str,
        actor_id: str,
        expected_revision: int,
    ) -> SessionRecord[FleetOpsAgentState]:
        for value, name in (
            (session_id, "session_id"),
            (plan_id, "plan_id"),
            (action_plan_hash, "action_plan_hash"),
            (actor_id, "actor_id"),
        ):
            self._require_nonblank(value, name)
        record = await self._require_record(session_id)
        await self._require_actor(record, actor_id)
        if record.status is SessionStatus.EXPIRED:
            await self._audit_expired_once(record)
            raise SessionServiceError(SessionErrorCode.EXPIRED)
        if record.revision != expected_revision:
            await self._reject_stale(record, actor_id)
        if record.status is SessionStatus.RUNNING:
            raise SessionServiceError(SessionErrorCode.BUSY)
        if record.status is not SessionStatus.AWAITING_APPROVAL:
            raise SessionServiceError(SessionErrorCode.APPROVAL_MISMATCH)
        if record.state is None or record.state.awaiting_approval is None:
            raise SessionServiceError(SessionErrorCode.STATE_MISSING)
        request = record.state.awaiting_approval
        if (
            request.plan_id != plan_id
            or request.action_plan_hash != action_plan_hash
        ):
            raise SessionServiceError(SessionErrorCode.APPROVAL_MISMATCH)
        return record

    async def close_session(
        self,
        *,
        session_id: str,
        actor_id: str,
        expected_revision: int,
    ) -> None:
        self._require_nonblank(session_id, "session_id")
        self._require_nonblank(actor_id, "actor_id")
        record = await self._require_record(session_id)
        await self._require_actor(record, actor_id)
        if record.status is SessionStatus.EXPIRED:
            await self._audit_expired_once(record)
            raise SessionServiceError(SessionErrorCode.EXPIRED)
        if record.revision != expected_revision:
            await self._audit_lifecycle(
                "stale_revision_rejected",
                record,
                error_code=SessionErrorCode.STALE_REVISION.value,
            )
            raise SessionServiceError(SessionErrorCode.STALE_REVISION)
        if record.status is SessionStatus.RUNNING:
            raise SessionServiceError(SessionErrorCode.BUSY)
        if record.status is SessionStatus.CLOSED:
            raise SessionServiceError(SessionErrorCode.CLOSED)

        now = self._now()
        closed = replace(
            record,
            status=SessionStatus.CLOSED,
            revision=record.revision + 1,
            updated_at=now,
            expires_at=max(record.expires_at, now),
        )
        if not await self._repository.compare_and_set(
            closed,
            expected_revision=record.revision,
        ):
            current = await self._require_record(session_id)
            await self._reject_stale(current, actor_id)
        if self._local_resources is not None:
            await self._local_resources.cleanup_session(session_id)
        await self._audit_lifecycle("session_closed", closed)

    async def expire_due_sessions(self) -> tuple[str, ...]:
        records = await self._repository.claim_expired(self._now())
        for record in records:
            await self._audit_expired_once(record)
        return tuple(record.session_id for record in records)

    async def _attach_local_resources(
        self, context: RunContext, session_id: str
    ) -> None:
        if self._local_resources is None:
            return
        handles = await self._local_resources.active_processes(session_id)
        context.resource_snapshot = tuple(
            {
                "process_id": item.process_id,
                "status": "running",
                "retention_scope": item.retention_scope.value,
                "source_run_id": item.source_run_id,
            }
            for item in handles
        )

    async def _execute_claimed(
        self,
        claimed: SessionRecord[FleetOpsAgentState],
        context: RunContext,
        operation: Awaitable[RunOutcome[FleetOpsAgentState]],
    ) -> SessionTurnResult:
        task = asyncio.current_task()
        if task is None:
            raise RuntimeError("Session Run requires an asyncio Task")
        async with self._lifecycle_lock:
            if not self._accepting_turns:
                context.cancellation.cancel()
            self._active_runs[task] = context
        cleanup_reason = LocalRunCleanupReason.COMPLETED
        try:
            return await self._execute_claimed_active(
                claimed, context, operation
            )
        except asyncio.CancelledError:
            cleanup_reason = LocalRunCleanupReason.CANCELLED
            raise
        except Exception:
            cleanup_reason = LocalRunCleanupReason.FAILED
            raise
        finally:
            try:
                if self._local_resources is not None:
                    await asyncio.shield(
                        self._local_resources.cleanup_run(
                            claimed.session_id,
                            context.run_id,
                            cleanup_reason,
                        )
                    )
            finally:
                async with self._lifecycle_lock:
                    self._active_runs.pop(task, None)

    async def _execute_claimed_active(
        self,
        claimed: SessionRecord[FleetOpsAgentState],
        context: RunContext,
        operation: Awaitable[RunOutcome[FleetOpsAgentState]],
    ) -> SessionTurnResult:
        try:
            outcome = await operation
        except asyncio.CancelledError:
            try:
                await asyncio.shield(
                    self._record_failed_run(
                        claimed, context, "session_run_cancelled"
                    )
                )
            except Exception:
                pass
            raise
        except Exception as exc:
            await self._record_failed_run(
                claimed, context, SessionErrorCode.RUN_FAILED.value
            )
            raise SessionServiceError(SessionErrorCode.RUN_FAILED) from exc

        if outcome.state.response is None and outcome.status in {
            RunStatus.BUDGET_EXCEEDED,
            RunStatus.DEADLINE_INSUFFICIENT,
            RunStatus.MODEL_RETRY_EXHAUSTED,
        }:
            code = outcome.status.value
            outcome = replace(
                outcome,
                error_code=code,
                state=outcome.state.model_copy(
                    update={
                        "error_code": code,
                        "response": project_run_termination(
                            outcome.state,
                            run_id=context.run_id,
                            error_code=code,
                        ),
                    }
                ),
            )
        await self._observe_run(claimed, context, outcome)
        final = self._completed_record(claimed, context.run_id, outcome)
        if not await self._repository.compare_and_set(
            final,
            expected_revision=claimed.revision,
        ):
            raise SessionServiceError(SessionErrorCode.RUN_FAILED)
        response = outcome.state.response
        try:
            await self._append_audit(
                SessionRunAuditRecord(
                    occurred_at=self._now(),
                    session_id=final.session_id,
                    run_id=context.run_id,
                    actor_id=final.actor_id,
                    environment_id=final.environment_id,
                    revision=final.revision,
                    session_status=final.status.value,
                    response_status=response.status.value if response else None,
                    error_code=outcome.error_code
                    or (response.error_code if response else None),
                )
            )
        except SessionServiceError:
            await self._mark_claim_failed(final)
            raise
        if response is None:
            raise SessionServiceError(SessionErrorCode.RUN_FAILED)
        return SessionTurnResult(
            session_id=final.session_id,
            revision=final.revision,
            run_id=context.run_id,
            session_status=final.status,
            response=response,
        )

    async def _observe_run(
        self,
        claimed: SessionRecord[FleetOpsAgentState],
        context: RunContext,
        outcome: RunOutcome[FleetOpsAgentState],
    ) -> None:
        if self._run_observer is None:
            return
        snapshot = {
            "session_id": claimed.session_id,
            "session_revision": claimed.revision,
            "run_id": context.run_id,
            "status": outcome.status.value,
            "last_node": outcome.last_node,
            "error_code": outcome.error_code,
            "error_message": outcome.error_message,
            "budget": asdict(outcome.budget),
            "state": outcome.state.model_dump(mode="json"),
        }
        try:
            await self._run_observer.observe_session_run(snapshot)
        except asyncio.CancelledError:
            raise
        except Exception:
            logging.getLogger(__name__).warning(
                "optional Session run observer failed", exc_info=True
            )

    def _completed_record(
        self,
        claimed: SessionRecord[FleetOpsAgentState],
        run_id: str,
        outcome: RunOutcome[FleetOpsAgentState],
    ) -> SessionRecord[FleetOpsAgentState]:
        response = outcome.state.response
        status = self._status_for(outcome.status, response)
        budget = outcome.budget
        usage = claimed.usage
        now = self._now()
        return replace(
            claimed,
            state=outcome.state,
            status=status,
            revision=claimed.revision + 1,
            run_ids=claimed.run_ids + (run_id,),
            updated_at=now,
            expires_at=now + self._idle_ttl,
            usage=SessionUsage(
                total_runs=usage.total_runs + 1,
                total_llm_calls=usage.total_llm_calls + budget.llm_calls,
                total_tool_calls=usage.total_tool_calls + budget.tool_calls,
                total_tokens=usage.total_tokens + budget.tokens,
            ),
        )

    async def _record_failed_run(
        self,
        claimed: SessionRecord[FleetOpsAgentState],
        context: RunContext,
        error_code: str,
    ) -> None:
        now = self._now()
        failed = replace(
            claimed,
            status=SessionStatus.FAILED,
            revision=claimed.revision + 1,
            run_ids=claimed.run_ids + (context.run_id,),
            updated_at=now,
            expires_at=now + self._idle_ttl,
        )
        if await self._repository.compare_and_set(
            failed,
            expected_revision=claimed.revision,
        ):
            await self._append_audit(
                SessionRunAuditRecord(
                    occurred_at=now,
                    session_id=failed.session_id,
                    run_id=context.run_id,
                    actor_id=failed.actor_id,
                    environment_id=failed.environment_id,
                    revision=failed.revision,
                    session_status=failed.status.value,
                    response_status=None,
                    error_code=error_code,
                )
            )

    async def _mark_claim_failed(
        self, record: SessionRecord[FleetOpsAgentState]
    ) -> None:
        now = self._now()
        await self._repository.compare_and_set(
            replace(
                record,
                status=SessionStatus.FAILED,
                revision=record.revision + 1,
                updated_at=now,
                expires_at=now + self._idle_ttl,
            ),
            expected_revision=record.revision,
        )

    async def _require_record(
        self, session_id: str
    ) -> SessionRecord[FleetOpsAgentState]:
        record = await self._repository.get(session_id)
        if record is None:
            raise SessionServiceError(SessionErrorCode.NOT_FOUND)
        return record

    async def _require_actor(
        self,
        record: SessionRecord[FleetOpsAgentState],
        actor_id: str,
    ) -> None:
        if record.actor_id == actor_id:
            return
        await self._audit_lifecycle(
            "actor_mismatch_rejected",
            record,
            actor_id=actor_id,
            error_code=SessionErrorCode.ACTOR_MISMATCH.value,
        )
        raise SessionServiceError(SessionErrorCode.ACTOR_MISMATCH)

    async def _require_submittable(
        self,
        record: SessionRecord[FleetOpsAgentState],
        expected_revision: int,
    ) -> None:
        if record.status is SessionStatus.EXPIRED:
            await self._audit_expired_once(record)
            raise SessionServiceError(SessionErrorCode.EXPIRED)
        if record.status is SessionStatus.CLOSED:
            raise SessionServiceError(SessionErrorCode.CLOSED)
        if record.status is SessionStatus.FAILED:
            raise SessionServiceError(SessionErrorCode.RUN_FAILED)
        if record.revision != expected_revision:
            await self._audit_lifecycle(
                "stale_revision_rejected",
                record,
                error_code=SessionErrorCode.STALE_REVISION.value,
            )
            raise SessionServiceError(SessionErrorCode.STALE_REVISION)
        if record.status is SessionStatus.RUNNING:
            raise SessionServiceError(SessionErrorCode.BUSY)
        if record.status is SessionStatus.AWAITING_APPROVAL:
            raise SessionServiceError(SessionErrorCode.APPROVAL_REQUIRED)

    async def _reject_stale(
        self,
        record: SessionRecord[FleetOpsAgentState],
        actor_id: str,
    ) -> None:
        await self._require_actor(record, actor_id)
        await self._audit_lifecycle(
            "stale_revision_rejected",
            record,
            error_code=SessionErrorCode.STALE_REVISION.value,
        )
        raise SessionServiceError(SessionErrorCode.STALE_REVISION)

    async def _audit_expired_once(
        self, record: SessionRecord[FleetOpsAgentState]
    ) -> None:
        if (
            record.status is not SessionStatus.EXPIRED
            or record.session_id in self._expired_audited
        ):
            return
        if self._local_resources is not None:
            await self._local_resources.cleanup_session(
                record.session_id, reason="session_expired"
            )
        await self._audit_lifecycle("session_expired", record)
        self._expired_audited.add(record.session_id)

    async def _audit_lifecycle(
        self,
        event: str,
        record: SessionRecord[FleetOpsAgentState],
        *,
        actor_id: str | None = None,
        error_code: str | None = None,
    ) -> None:
        await self._append_audit(
            SessionLifecycleAuditRecord(
                event=event,
                occurred_at=self._now(),
                session_id=record.session_id,
                actor_id=actor_id or record.actor_id,
                environment_id=record.environment_id,
                revision=record.revision,
                session_status=record.status.value,
                error_code=error_code,
            )
        )

    async def _append_audit(
        self,
        record: SessionRunAuditRecord | SessionLifecycleAuditRecord,
    ) -> None:
        try:
            await self._audit.append(record)
        except Exception as exc:
            raise SessionServiceError(SessionErrorCode.RUN_FAILED) from exc

    @staticmethod
    def _status_for(
        run_status: RunStatus,
        response: FleetOpsResponse | None,
    ) -> SessionStatus:
        if run_status is RunStatus.FAILED or response is None:
            return SessionStatus.FAILED
        if response.status is FleetOpsResponseStatus.NEEDS_USER_INPUT:
            return SessionStatus.AWAITING_USER_INPUT
        if response.status is FleetOpsResponseStatus.NEEDS_APPROVAL:
            return SessionStatus.AWAITING_APPROVAL
        return SessionStatus.OPEN

    @staticmethod
    def _spec_from_record(record: SessionRecord[FleetOpsAgentState]) -> RunSpec:
        return RunSpec(
            agent_id=record.agent_id,
            agent_version=record.agent_version,
            workflow_id=record.workflow_id,
            workflow_version=record.workflow_version,
            environment_id=record.environment_id,
            model_id=record.model_id,
            tool_names=record.tool_names,
            prompt_version=record.prompt_version,
            policy_version=record.policy_version,
        )

    @staticmethod
    def _metadata(record: SessionRecord[FleetOpsAgentState]) -> SessionMetadata:
        return SessionMetadata(
            session_id=record.session_id,
            actor_id=record.actor_id,
            environment_id=record.environment_id,
            agent_id=record.agent_id,
            agent_version=record.agent_version,
            workflow_id=record.workflow_id,
            workflow_version=record.workflow_version,
            prompt_version=record.prompt_version,
            model_id=record.model_id,
            tool_names=record.tool_names,
            policy_version=record.policy_version,
            status=record.status,
            revision=record.revision,
            run_ids=record.run_ids,
            created_at=record.created_at,
            updated_at=record.updated_at,
            expires_at=record.expires_at,
            usage=record.usage,
        )

    def _now(self) -> datetime:
        value = self._clock()
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("session clock must return an aware datetime")
        return value.astimezone(timezone.utc)

    def _require_accepting(self) -> None:
        if not self._accepting_turns:
            raise SessionServiceError(SessionErrorCode.UNAVAILABLE)

    def _new_session_id(self) -> str:
        value = self._session_id_factory()
        if not value or not value.strip():
            raise ValueError("session id factory returned a blank value")
        return value

    @staticmethod
    def _require_nonblank(value: str, field_name: str) -> None:
        if not value or not value.strip():
            raise ValueError(f"{field_name} must not be blank")
