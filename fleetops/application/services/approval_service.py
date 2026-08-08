"""Persistent approval decisions and atomic single-use authorization."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol

from fleetops.application.services.action_plan_service import (
    ActionPlan,
    ApprovalError,
    ApprovalRecord,
    ApprovalService,
    ApprovalSubject,
    ExecutionAuthorization,
    RemoteActionPlanSubject,
    StepApprovalStatus,
)


@dataclass(frozen=True, slots=True)
class PersistedApprovalState:
    status: str
    subject: ApprovalSubject
    approval: ApprovalRecord | None = None
    authorization: ExecutionAuthorization | None = None


class ApprovalPersistence(Protocol):
    async def get_action_plan_approval_state(
        self, session_id: str, plan_id: str
    ) -> PersistedApprovalState | None: ...

    async def save_action_step_subject(
        self, plan: ActionPlan, subject: ApprovalSubject
    ) -> bool: ...

    async def save_action_plan_approval(
        self,
        plan: ActionPlan,
        subject: ApprovalSubject,
        approval: ApprovalRecord,
        authorization: ExecutionAuthorization,
    ) -> bool: ...

    async def save_action_plan_denial(
        self, plan: ActionPlan, approval: ApprovalRecord
    ) -> bool: ...

    async def consume_action_authorization(
        self, plan: ActionPlan, authorization: ExecutionAuthorization
    ) -> bool: ...


class PersistentApprovalService:
    """Approval service whose decisions survive process reconstruction."""

    def __init__(self, persistence: ApprovalPersistence) -> None:
        self._persistence = persistence

    async def decide_step(
        self,
        plan: ActionPlan,
        *,
        step_id: str,
        approved: bool,
        actor_id: str,
        action_plan_hash: str,
        session_revision: int,
    ) -> RemoteActionPlanSubject:
        state = await self._require_pending(plan)
        ledger = await self._rehydrate(plan, state.subject)
        subject = await ledger.decide_step(
            plan,
            step_id=step_id,
            approved=approved,
            actor_id=actor_id,
            action_plan_hash=action_plan_hash,
            session_revision=session_revision,
        )
        if not await self._persistence.save_action_step_subject(plan, subject):
            raise ApprovalError(
                "approval_concurrent_decision",
                "Action plan approval changed concurrently",
            )
        return subject

    async def approve(
        self,
        plan: ActionPlan,
        *,
        actor_id: str,
        action_plan_hash: str,
        session_revision: int,
    ) -> tuple[ApprovalRecord, ExecutionAuthorization]:
        state = await self._state(plan)
        if state.status in {"approved", "executing"}:
            if state.approval is None or state.authorization is None:
                raise ApprovalError(
                    "approval_record_incomplete",
                    "Persisted action-plan approval is incomplete",
                )
            return state.approval, state.authorization
        if state.status != "pending":
            raise ApprovalError("approval_already_decided", "Action plan was already decided")
        ledger = await self._rehydrate(plan, state.subject)
        approval, authorization = await ledger.approve(
            plan,
            actor_id=actor_id,
            action_plan_hash=action_plan_hash,
            session_revision=session_revision,
        )
        if await self._persistence.save_action_plan_approval(
            plan, approval.subject, approval, authorization
        ):
            return approval, authorization
        canonical = await self._state(plan)
        if canonical.approval is None or canonical.authorization is None:
            raise ApprovalError(
                "approval_concurrent_decision",
                "Action plan approval changed concurrently",
            )
        return canonical.approval, canonical.authorization

    async def deny(
        self,
        plan: ActionPlan,
        *,
        actor_id: str,
        action_plan_hash: str,
        session_revision: int,
    ) -> ApprovalRecord:
        state = await self._state(plan)
        if state.status == "denied" and state.approval is not None:
            return state.approval
        if state.status != "pending":
            raise ApprovalError("approval_already_decided", "Action plan was already decided")
        ledger = await self._rehydrate(plan, state.subject)
        approval = await ledger.deny(
            plan,
            actor_id=actor_id,
            action_plan_hash=action_plan_hash,
            session_revision=session_revision,
        )
        if not await self._persistence.save_action_plan_denial(plan, approval):
            canonical = await self._state(plan)
            if canonical.status == "denied" and canonical.approval is not None:
                return canonical.approval
            raise ApprovalError(
                "approval_concurrent_decision",
                "Action plan approval changed concurrently",
            )
        return approval

    async def consume(
        self,
        plan: ActionPlan,
        approval: ApprovalRecord,
        authorization: ExecutionAuthorization,
    ) -> None:
        state = await self._state(plan)
        if state.approval != approval or state.authorization != authorization:
            raise ApprovalError("authorization_invalid", "Execution authorization is invalid")
        ledger = ApprovalService(
            clock=lambda: approval.decided_at,
            id_factory=lambda prefix: (
                approval.approval_id
                if prefix == "approval"
                else authorization.authorization_id
            ),
        )
        await self._apply_step_decisions(ledger, plan, approval.subject)
        expected_approval, expected_authorization = await ledger.approve(
            plan,
            actor_id=approval.actor_id,
            action_plan_hash=plan.action_plan_hash,
            session_revision=plan.session_revision,
        )
        if expected_approval != approval or expected_authorization != authorization:
            raise ApprovalError("authorization_invalid", "Execution authorization is invalid")
        # Validate expiry against real time before the database compare-and-update.
        if authorization.expires_at <= datetime.now(timezone.utc):
            raise ApprovalError("authorization_expired", "Execution authorization expired")
        if not await self._persistence.consume_action_authorization(plan, authorization):
            raise ApprovalError(
                "authorization_consumed",
                "Execution authorization was already consumed",
            )

    async def _state(self, plan: ActionPlan) -> PersistedApprovalState:
        state = await self._persistence.get_action_plan_approval_state(
            plan.session_id, plan.plan_id
        )
        if state is None:
            raise ApprovalError("action_plan_not_found", "Action plan was not found")
        return state

    async def _require_pending(self, plan: ActionPlan) -> PersistedApprovalState:
        state = await self._state(plan)
        if state.status != "pending":
            raise ApprovalError("approval_already_decided", "Action plan was already decided")
        return state

    @classmethod
    async def _rehydrate(
        cls, plan: ActionPlan, subject: ApprovalSubject
    ) -> ApprovalService:
        ledger = ApprovalService()
        await cls._apply_step_decisions(ledger, plan, subject)
        return ledger

    @staticmethod
    async def _apply_step_decisions(
        ledger: ApprovalService,
        plan: ActionPlan,
        subject: ApprovalSubject,
    ) -> None:
        if not isinstance(subject, RemoteActionPlanSubject):
            return
        for item in subject.step_approvals:
            if item.approval is StepApprovalStatus.PENDING:
                continue
            await ledger.decide_step(
                plan,
                step_id=item.step_id,
                approved=item.approval is StepApprovalStatus.USER_APPROVED,
                actor_id=item.actor_id or plan.actor_id,
                action_plan_hash=plan.action_plan_hash,
                session_revision=plan.session_revision,
            )
