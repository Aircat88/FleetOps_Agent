"""Immutable action plans, typed approvals, and single-use authorizations."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from enum import StrEnum
import hashlib
import json
from secrets import token_urlsafe
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from fleetops.application.ports.local_execution import FrozenLocalExecution

from fleetops.application.ports.policy import (
    CapabilityProtocol,
    EffectClass,
    PermissionRequest,
    PolicyDecision,
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _stable_json(value: Any) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )




class StepApprovalStatus(StrEnum):
    PENDING = "pending"
    USER_APPROVED = "approved"
    USER_REJECTED = "rejected"


class StepApproval(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    step_id: str = Field(min_length=1)
    batch_id: str = Field(min_length=1)
    approval: StepApprovalStatus
    reason: str = ""
    actor_id: str | None = None


class LocalCallApprovalSubject(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["local_call"] = "local_call"
    execution: FrozenLocalExecution
    execution_digest: str = Field(min_length=64, max_length=64)
    policy_reason_code: str = Field(min_length=1)
    matched_rule_ids: tuple[str, ...]


class ToolCallApprovalSubject(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["tool_call"] = "tool_call"
    tool_name: str = Field(min_length=1)
    arguments_digest: str = Field(min_length=64, max_length=64)
    tool_schema_hash: str = Field(min_length=64, max_length=64)
    policy_reason_code: str = Field(min_length=1)
    matched_rule_ids: tuple[str, ...]


class RemoteActionPlanSubject(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["remote_action_plan"] = "remote_action_plan"
    step_approvals: tuple[StepApproval, ...] = Field(min_length=1)


ApprovalSubject = Annotated[
    LocalCallApprovalSubject | ToolCallApprovalSubject | RemoteActionPlanSubject,
    Field(discriminator="kind"),
]


class ActionPlan(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    plan_id: str = Field(min_length=1)
    plan_version: str = "action-plan-v3"
    created_at: datetime
    expires_at: datetime
    actor_id: str = Field(min_length=1)
    session_id: str = Field(min_length=1)
    session_revision: int = Field(ge=1)
    environment_id: str = Field(min_length=1)
    source_run_id: str = Field(min_length=1)
    source_call_id: str = Field(min_length=1)
    tool_name: str = Field(min_length=1)
    target_ids: tuple[str, ...]
    validated_arguments: dict[str, Any]
    permission_snapshot: dict[str, Any]
    tool_schema_hash: str = Field(min_length=64, max_length=64)
    parser_id: str | None = None
    parser_version: str | None = None
    policy_version: str = Field(min_length=1)
    executor_version: str = Field(min_length=1)
    inventory_snapshot_id: str | None = None
    policy_rule_ids: tuple[str, ...] = Field(min_length=1)
    policy_disposition: str = Field(default="require_approval", pattern="^require_approval$")
    action_plan_hash: str = Field(min_length=64, max_length=64)
    subject: ApprovalSubject

    @field_validator("created_at", "expires_at")
    @classmethod
    def require_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("action plan timestamps must be UTC aware")
        return value

    def hash_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude={"action_plan_hash"})


class ApprovalDecision(StrEnum):
    APPROVED = "approved"
    DENIED = "denied"


class ApprovalRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    approval_id: str = Field(min_length=1)
    plan_id: str = Field(min_length=1)
    action_plan_hash: str = Field(min_length=64, max_length=64)
    subject: ApprovalSubject
    subject_digest: str = Field(min_length=64, max_length=64)
    actor_id: str = Field(min_length=1)
    environment_id: str = Field(min_length=1)
    session_id: str = Field(min_length=1)
    session_revision: int = Field(ge=1)
    decision: ApprovalDecision
    decided_at: datetime

    @field_validator("decided_at")
    @classmethod
    def require_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("approval timestamp must be UTC aware")
        return value


class ExecutionAuthorization(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    authorization_id: str = Field(min_length=1)
    approval_id: str = Field(min_length=1)
    plan_id: str = Field(min_length=1)
    action_plan_hash: str = Field(min_length=64, max_length=64)
    subject: ApprovalSubject
    subject_digest: str = Field(min_length=64, max_length=64)
    actor_id: str = Field(min_length=1)
    environment_id: str = Field(min_length=1)
    session_id: str = Field(min_length=1)
    session_revision: int = Field(ge=1)
    issued_at: datetime
    expires_at: datetime
    max_uses: int = Field(default=1, ge=1, le=1)

    @field_validator("issued_at", "expires_at")
    @classmethod
    def require_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("authorization timestamps must be UTC aware")
        return value


class ApprovalRequest(BaseModel):
    """Trusted Directive payload stored in Agent state and shown by clients."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    plan: ActionPlan
    subject: ApprovalSubject

    @model_validator(mode="after")
    def require_matching_subject(self) -> ApprovalRequest:
        if self.subject.kind != self.plan.subject.kind:
            raise ValueError("approval request subject kind does not match action plan")
        if isinstance(
            self.subject, (LocalCallApprovalSubject, ToolCallApprovalSubject)
        ):
            if self.subject != self.plan.subject:
                raise ValueError(
                    "approval request must preserve the frozen call subject"
                )
            return self
        assert isinstance(self.plan.subject, RemoteActionPlanSubject)
        planned_steps = tuple(
            (item.step_id, item.batch_id)
            for item in self.plan.subject.step_approvals
        )
        current_steps = tuple(
            (item.step_id, item.batch_id)
            for item in self.subject.step_approvals
        )
        if current_steps != planned_steps:
            raise ValueError("remote approval request must preserve planned step identity")
        return self

    @property
    def plan_id(self) -> str:
        return self.plan.plan_id

    @property
    def action_plan_hash(self) -> str:
        return self.plan.action_plan_hash

    @property
    def expires_at(self) -> datetime:
        return self.plan.expires_at


class ApprovalError(RuntimeError):
    def __init__(self, code: str, safe_message: str) -> None:
        self.code = code
        self.safe_message = safe_message
        super().__init__(safe_message)


class ActionPlanService:
    version = "action-plan-v3"

    def __init__(
        self,
        *,
        ttl: timedelta = timedelta(minutes=10),
        clock: Callable[[], datetime] = _utc_now,
        id_factory: Callable[[], str] | None = None,
    ) -> None:
        if ttl <= timedelta(0):
            raise ValueError("action plan TTL must be positive")
        self._ttl = ttl
        self._clock = clock
        self._id_factory = id_factory or (lambda: f"plan-{token_urlsafe(18)}")

    def create(
        self,
        *,
        actor_id: str,
        session_id: str,
        session_revision: int,
        environment_id: str,
        source_run_id: str,
        source_call_id: str,
        tool_name: str,
        target_ids: tuple[str, ...],
        validated_arguments: dict[str, Any],
        permission: PermissionRequest,
        decision: PolicyDecision,
    ) -> ActionPlan:
        now = self._clock().astimezone(timezone.utc)
        permission_snapshot = self.permission_snapshot(permission)
        if permission.protocol.value == "local_shell":
            if permission.local_execution is None:
                raise ValueError("local approval subject requires frozen execution")
            subject: ApprovalSubject = LocalCallApprovalSubject(
                execution=permission.local_execution,
                execution_digest=permission.local_execution.execution_digest,
                policy_reason_code=decision.reason_code,
                matched_rule_ids=decision.matched_rule_ids,
            )
        elif permission.protocol in {
            CapabilityProtocol.SHELL_ARGV,
            CapabilityProtocol.CONTROLLED_SHELL,
        } and any(
            clause.effect_class is EffectClass.WRITE
            for clause in permission.clauses
        ):
            subject = RemoteActionPlanSubject(
                step_approvals=tuple(
                    StepApproval(
                        step_id=clause.step_id or source_call_id,
                        batch_id=clause.batch_id or "local",
                        approval=StepApprovalStatus.PENDING,
                        reason=decision.reason_code,
                    )
                    for clause in permission.clauses
                    if clause.effect_class is EffectClass.WRITE
                )
            )
        else:
            subject = ToolCallApprovalSubject(
                tool_name=tool_name,
                arguments_digest=hashlib.sha256(
                    _stable_json(validated_arguments).encode("utf-8")
                ).hexdigest(),
                tool_schema_hash=permission.tool_schema_hash,
                policy_reason_code=decision.reason_code,
                matched_rule_ids=decision.matched_rule_ids,
            )
        payload = dict(
            plan_id=self._id_factory(),
            plan_version=self.version,
            created_at=now,
            expires_at=now + self._ttl,
            actor_id=actor_id,
            session_id=session_id,
            session_revision=session_revision,
            environment_id=environment_id,
            source_run_id=source_run_id,
            source_call_id=source_call_id,
            tool_name=tool_name,
            target_ids=target_ids,
            validated_arguments=validated_arguments,
            permission_snapshot=permission_snapshot,
            tool_schema_hash=permission.tool_schema_hash,
            parser_id=permission.parser_id,
            parser_version=permission.parser_version,
            policy_version=permission.policy_version,
            executor_version=permission.executor_version,
            inventory_snapshot_id=permission.inventory_snapshot_id,
            policy_rule_ids=decision.matched_rule_ids,
            policy_disposition=decision.disposition.value,
            subject=subject,
        )
        provisional = ActionPlan(**payload, action_plan_hash="0" * 64)
        digest = hashlib.sha256(
            _stable_json(provisional.hash_payload()).encode("utf-8")
        ).hexdigest()
        return provisional.model_copy(update={"action_plan_hash": digest})

    @staticmethod
    def verify(plan: ActionPlan) -> None:
        digest = hashlib.sha256(
            _stable_json(plan.hash_payload()).encode("utf-8")
        ).hexdigest()
        if digest != plan.action_plan_hash:
            raise ApprovalError("action_plan_tampered", "Action plan hash does not match")

    @staticmethod
    def permission_snapshot(permission: PermissionRequest) -> dict[str, Any]:
        return _jsonable(permission)


class ApprovalService:
    """Process-local approval ledger with atomic one-time authorization consumption."""

    def __init__(
        self,
        *,
        clock: Callable[[], datetime] = _utc_now,
        id_factory: Callable[[str], str] | None = None,
    ) -> None:
        self._clock = clock
        self._id_factory = id_factory or (lambda prefix: f"{prefix}-{token_urlsafe(18)}")
        self._lock = asyncio.Lock()
        self._approvals: dict[str, ApprovalRecord] = {}
        self._authorization_by_plan: dict[str, ExecutionAuthorization] = {}
        self._consumed: set[str] = set()
        self._step_decisions: dict[str, tuple[StepApproval, ...]] = {}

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
        ActionPlanService.verify(plan)
        now = self._clock().astimezone(timezone.utc)
        self._validate_request(plan, actor_id, action_plan_hash, session_revision, now)
        async with self._lock:
            if plan.plan_id in self._approvals:
                raise ApprovalError("approval_already_decided", "Action plan was already decided")
            if not isinstance(plan.subject, RemoteActionPlanSubject):
                raise ApprovalError(
                    "approval_subject_not_step_based",
                    "Approval subject does not contain remote steps",
                )
            decisions = self._step_decisions.get(
                plan.plan_id, plan.subject.step_approvals
            )
            matches = tuple(item for item in decisions if item.step_id == step_id)
            if len(matches) != 1:
                raise ApprovalError("approval_step_not_found", "Action plan step was not found")
            current = matches[0]
            if current.approval is not StepApprovalStatus.PENDING:
                raise ApprovalError("approval_step_already_decided", "Action plan step was already decided")
            status = (
                StepApprovalStatus.USER_APPROVED
                if approved
                else StepApprovalStatus.USER_REJECTED
            )
            updated = tuple(
                item.model_copy(
                    update={
                        "approval": status,
                        "reason": "operator decision",
                        "actor_id": actor_id,
                    }
                )
                if item.step_id == step_id
                else item
                for item in decisions
            )
            self._step_decisions[plan.plan_id] = updated
            return plan.subject.model_copy(update={"step_approvals": updated})

    async def approve(
        self,
        plan: ActionPlan,
        *,
        actor_id: str,
        action_plan_hash: str,
        session_revision: int,
    ) -> tuple[ApprovalRecord, ExecutionAuthorization]:
        ActionPlanService.verify(plan)
        now = self._clock().astimezone(timezone.utc)
        self._validate_request(plan, actor_id, action_plan_hash, session_revision, now)
        async with self._lock:
            if plan.plan_id in self._approvals:
                raise ApprovalError("approval_already_decided", "Action plan was already decided")
            approved_subject: ApprovalSubject = plan.subject
            if isinstance(plan.subject, RemoteActionPlanSubject):
                step_approvals = self._step_decisions.get(
                    plan.plan_id, plan.subject.step_approvals
                )
                if any(
                    item.approval is StepApprovalStatus.PENDING
                    for item in step_approvals
                ):
                    raise ApprovalError(
                        "approval_steps_pending",
                        "Every pending action-plan step must be decided before execution",
                    )
                if not any(
                    item.approval is StepApprovalStatus.USER_APPROVED
                    for item in step_approvals
                ):
                    raise ApprovalError(
                        "approval_no_steps_selected",
                        "No action-plan steps were approved for execution",
                    )
                approved_subject = plan.subject.model_copy(
                    update={"step_approvals": step_approvals}
                )
            digest = _subject_digest(approved_subject)
            approval = ApprovalRecord(
                approval_id=self._id_factory("approval"),
                plan_id=plan.plan_id,
                action_plan_hash=plan.action_plan_hash,
                subject=approved_subject,
                subject_digest=digest,
                actor_id=actor_id,
                environment_id=plan.environment_id,
                session_id=plan.session_id,
                session_revision=plan.session_revision,
                decision=ApprovalDecision.APPROVED,
                decided_at=now,
            )
            authorization = ExecutionAuthorization(
                authorization_id=self._id_factory("authorization"),
                approval_id=approval.approval_id,
                plan_id=plan.plan_id,
                action_plan_hash=plan.action_plan_hash,
                subject=approved_subject,
                subject_digest=digest,
                actor_id=actor_id,
                environment_id=plan.environment_id,
                session_id=plan.session_id,
                session_revision=plan.session_revision,
                issued_at=now,
                expires_at=plan.expires_at,
            )
            self._approvals[plan.plan_id] = approval
            self._authorization_by_plan[plan.plan_id] = authorization
            self._step_decisions.pop(plan.plan_id, None)
            return approval, authorization

    async def deny(
        self,
        plan: ActionPlan,
        *,
        actor_id: str,
        action_plan_hash: str,
        session_revision: int,
    ) -> ApprovalRecord:
        ActionPlanService.verify(plan)
        now = self._clock().astimezone(timezone.utc)
        self._validate_request(plan, actor_id, action_plan_hash, session_revision, now)
        async with self._lock:
            if plan.plan_id in self._approvals:
                raise ApprovalError("approval_already_decided", "Action plan was already decided")
            approval = ApprovalRecord(
                approval_id=self._id_factory("approval"),
                plan_id=plan.plan_id,
                action_plan_hash=plan.action_plan_hash,
                subject=plan.subject,
                subject_digest=_subject_digest(plan.subject),
                actor_id=actor_id,
                environment_id=plan.environment_id,
                session_id=plan.session_id,
                session_revision=plan.session_revision,
                decision=ApprovalDecision.DENIED,
                decided_at=now,
            )
            self._approvals[plan.plan_id] = approval
            self._step_decisions.pop(plan.plan_id, None)
            return approval

    async def consume(
        self,
        plan: ActionPlan,
        approval: ApprovalRecord,
        authorization: ExecutionAuthorization,
    ) -> None:
        ActionPlanService.verify(plan)
        now = self._clock().astimezone(timezone.utc)
        async with self._lock:
            expected_approval = self._approvals.get(plan.plan_id)
            expected_authorization = self._authorization_by_plan.get(plan.plan_id)
            if expected_approval != approval or expected_authorization != authorization:
                raise ApprovalError("authorization_invalid", "Execution authorization is invalid")
            if approval.decision is not ApprovalDecision.APPROVED:
                raise ApprovalError("plan_not_approved", "Action plan is not approved")
            if authorization.expires_at <= now:
                raise ApprovalError("authorization_expired", "Execution authorization expired")
            if authorization.authorization_id in self._consumed:
                raise ApprovalError("authorization_consumed", "Execution authorization was already consumed")
            if (
                authorization.action_plan_hash != plan.action_plan_hash
                or authorization.subject_digest != approval.subject_digest
                or authorization.subject_digest != _subject_digest(authorization.subject)
                or approval.subject_digest != _subject_digest(approval.subject)
                or authorization.subject != approval.subject
                or authorization.actor_id != plan.actor_id
                or authorization.environment_id != plan.environment_id
                or authorization.session_id != plan.session_id
                or authorization.session_revision != plan.session_revision
            ):
                raise ApprovalError("authorization_scope_mismatch", "Authorization scope does not match plan")
            if isinstance(plan.subject, LocalCallApprovalSubject):
                if authorization.subject != plan.subject:
                    raise ApprovalError(
                        "authorization_subject_mismatch",
                        "Authorization subject does not match the local call",
                    )
            elif isinstance(plan.subject, ToolCallApprovalSubject):
                if authorization.subject != plan.subject:
                    raise ApprovalError(
                        "authorization_subject_mismatch",
                        "Authorization subject does not match the Tool call",
                    )
            elif not _remote_subject_matches_plan(
                plan.subject, authorization.subject
            ):
                raise ApprovalError(
                    "authorization_subject_mismatch",
                    "Authorization subject does not match the remote action plan",
                )
            self._consumed.add(authorization.authorization_id)

    @staticmethod
    def _validate_request(
        plan: ActionPlan,
        actor_id: str,
        action_plan_hash: str,
        session_revision: int,
        now: datetime,
    ) -> None:
        if plan.expires_at <= now:
            raise ApprovalError("action_plan_expired", "Action plan expired")
        if actor_id != plan.actor_id:
            raise ApprovalError("approval_actor_mismatch", "Approval actor does not match")
        if action_plan_hash != plan.action_plan_hash:
            raise ApprovalError("approval_hash_mismatch", "Approval hash does not match")
        if session_revision != plan.session_revision:
            raise ApprovalError("approval_revision_mismatch", "Approval revision does not match")


def _jsonable(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, StrEnum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    if hasattr(value, "__dataclass_fields__"):
        return {
            name: _jsonable(getattr(value, name))
            for name in value.__dataclass_fields__
        }
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_jsonable(item) for item in value]
    return value


def _subject_digest(subject: ApprovalSubject) -> str:
    return hashlib.sha256(
        _stable_json(subject.model_dump(mode="json")).encode("utf-8")
    ).hexdigest()


def _remote_subject_matches_plan(
    planned: RemoteActionPlanSubject,
    authorized: ApprovalSubject,
) -> bool:
    if not isinstance(authorized, RemoteActionPlanSubject):
        return False
    planned_steps = tuple(
        (item.step_id, item.batch_id)
        for item in planned.step_approvals
    )
    authorized_steps = tuple(
        (item.step_id, item.batch_id)
        for item in authorized.step_approvals
    )
    return planned_steps == authorized_steps
