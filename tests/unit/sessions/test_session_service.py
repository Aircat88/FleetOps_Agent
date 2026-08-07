from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from fleetops.agent_runtime.budgets import BudgetLimits, BudgetTracker
from fleetops.agent_runtime.run_context import RunContext, RunSpec
from fleetops.agent_runtime.workflow.types import RunOutcome, RunStatus
from fleetops.agents.fleetops.schemas import (
    FleetOpsResponse,
    FleetOpsResponseStatus,
    UserInputRequest,
)
from fleetops.agents.fleetops.session_schemas import (
    SessionErrorCode,
    SessionServiceError,
)
from fleetops.agents.fleetops.session_service import FleetOpsSessionService
from fleetops.agents.fleetops.session_expiry import SessionExpiryCoordinator
from fleetops.agents.fleetops.state import FleetOpsAgentState
from fleetops.application.ports.session_repository import SessionStatus
from fleetops.application.ports.local_execution import LocalRunCleanupReason
from fleetops.infrastructure.session.in_memory import InMemorySessionRepository
from fleetops.llm.types import LLMMessage, LLMRole
from fleetops.testing.fake_event_sink import MemoryEventSink
from fleetops.testing.fake_ports import MemoryAuditPort
from fleetops.application.services.action_plan_service import (
    ActionPlan,
    ApprovalDecision,
    ApprovalRecord,
    ApprovalRequest,
    ExecutionAuthorization,
    RemoteActionPlanSubject,
    StepApproval,
    StepApprovalStatus,
)


class MutableClock:
    def __init__(self, value: datetime) -> None:
        self.value = value

    def __call__(self) -> datetime:
        return self.value


class ScriptedAgent:
    def __init__(
        self,
        plans: list[tuple[RunStatus, FleetOpsResponse | None]],
    ) -> None:
        self.plans = deque(plans)
        self.run_calls = 0
        self.continue_calls = 0
        self.continued_states: list[FleetOpsAgentState] = []
        self.continue_gate: asyncio.Event | None = None

    async def run(self, request, context):
        self.run_calls += 1
        state = FleetOpsAgentState(
            query=request.query,
            environment_id=request.environment_id,
            messages=(LLMMessage(role=LLMRole.USER, content=request.query),),
            evidence_refs=("ev-1",),
        )
        return await self._outcome(state, context)

    async def continue_turn(self, state, user_input, context):
        self.continue_calls += 1
        self.continued_states.append(state)
        if self.continue_gate is not None:
            await self.continue_gate.wait()
        continued = state.model_copy(
            update={
                "query": user_input,
                "messages": state.messages
                + (LLMMessage(role=LLMRole.USER, content=user_input),),
                "response": None,
            }
        )
        return await self._outcome(continued, context)

    async def _outcome(self, state, context):
        context.budget.consume_llm_call()
        context.budget.add_tokens(10)
        status, response = self.plans.popleft()
        completed = state.model_copy(update={"response": response})
        return RunOutcome(
            status=status,
            state=completed,
            last_node="respond",
            error_code=None if response is not None else "workflow_failed",
            error_message=None if response is not None else "failed",
            budget=context.budget.snapshot(),
        )


class RecordingLocalResources:
    def __init__(self) -> None:
        self.runs: list[tuple[str, str, LocalRunCleanupReason]] = []
        self.sessions: list[tuple[str, str]] = []

    async def cleanup_run(
        self,
        session_id: str,
        run_id: str,
        reason: LocalRunCleanupReason = LocalRunCleanupReason.COMPLETED,
    ) -> None:
        self.runs.append((session_id, run_id, reason))

    async def active_processes(self, session_id: str):
        del session_id
        return ()

    async def cleanup_session(
        self, session_id: str, reason: str = "session_closed"
    ) -> None:
        self.sessions.append((session_id, reason))


def answered(text: str = "done") -> FleetOpsResponse:
    return FleetOpsResponse(
        status=FleetOpsResponseStatus.ANSWERED,
        answer=text,
    )


def needs_input() -> FleetOpsResponse:
    return FleetOpsResponse(
        status=FleetOpsResponseStatus.NEEDS_USER_INPUT,
        user_input_request=UserInputRequest(question="Which service?"),
    )


def pending_plan(now: datetime, *, with_steps: bool = False) -> ApprovalRequest:
    subject = RemoteActionPlanSubject(
        step_approvals=(
            StepApproval(
                step_id="write-1",
                batch_id="canary",
                approval=(
                    StepApprovalStatus.PENDING
                    if with_steps
                    else StepApprovalStatus.USER_APPROVED
                ),
                actor_id=None if with_steps else "actor-1",
            ),
        )
    )
    plan = ActionPlan(
            plan_id="plan-1",
            plan_version="action-plan-v3",
            created_at=now,
            expires_at=now + timedelta(minutes=10),
            actor_id="actor-1",
            session_id="s-test",
            session_revision=1,
            environment_id="demo",
            source_run_id="run-a",
            source_call_id="write-1",
            tool_name="linux_controlled_test",
            target_ids=("app-01",),
            validated_arguments={"command": "exact"},
            permission_snapshot={"scope": "exact"},
            tool_schema_hash="1" * 64,
            parser_id="tree-sitter-bash",
            parser_version="v1",
            policy_version="policy-v1",
            executor_version="executor-v1",
            policy_rule_ids=("rule-1",),
            action_plan_hash="2" * 64,
            subject=subject,
        )
    return ApprovalRequest(plan=plan, subject=subject)


def spec_factory(environment_id: str) -> RunSpec:
    return RunSpec(
        agent_id="fleetops",
        agent_version="v1",
        workflow_id="fleetops.workflow",
        workflow_version="v1",
        environment_id=environment_id,
        model_id="fake-model",
        tool_names=(),
        prompt_version="prompt-v1",
        policy_version="policy-v1",
    )


def context_factory(
    actor_id: str, spec: RunSpec, session_id: str, session_revision: int
) -> RunContext:
    assert session_id == "s-test"
    return RunContext.create(
        actor_id=actor_id,
        spec=spec,
        budget=BudgetTracker(BudgetLimits()),
        event_sink=MemoryEventSink(),
        session_id=session_id,
        session_revision=session_revision,
    )


def make_service(
    agent, clock, *, audit=None, run_observer=None, local_resources=None
):
    repository = InMemorySessionRepository[FleetOpsAgentState](clock=clock)
    actual_audit = audit or MemoryAuditPort()
    service = FleetOpsSessionService(
        agent=agent,
        repository=repository,
        run_spec_factory=spec_factory,
        context_factory=context_factory,
        audit=actual_audit,
        clock=clock,
        session_id_factory=lambda: "s-test",
        run_observer=run_observer,
        local_resources=local_resources,
    )
    return service, repository, actual_audit


@pytest.mark.asyncio
async def test_session_lifecycle_settles_local_resources():
    clock = MutableClock(datetime(2026, 7, 24, tzinfo=timezone.utc))
    resources = RecordingLocalResources()
    service, _, _ = make_service(
        ScriptedAgent([(RunStatus.COMPLETED, answered())]),
        clock,
        local_resources=resources,
    )
    started = await service.start_session(
        query="inspect", environment_id="demo", actor_id="actor-1"
    )
    await service.close_session(
        session_id=started.session_id,
        actor_id="actor-1",
        expected_revision=started.revision,
    )
    assert resources.sessions == [(started.session_id, "session_closed")]
    assert resources.runs == [
        (started.session_id, started.run_id, LocalRunCleanupReason.COMPLETED)
    ]

    expired_resources = RecordingLocalResources()
    expired_service, _, _ = make_service(
        ScriptedAgent([(RunStatus.COMPLETED, answered())]),
        clock,
        local_resources=expired_resources,
    )
    expired = await expired_service.start_session(
        query="inspect", environment_id="demo", actor_id="actor-1"
    )
    clock.value += timedelta(minutes=31)
    metadata = await expired_service.get_session(
        session_id=expired.session_id, actor_id="actor-1"
    )
    assert metadata.status is SessionStatus.EXPIRED
    assert expired_resources.sessions == [(expired.session_id, "session_expired")]


@pytest.mark.asyncio
async def test_failed_run_settles_run_scoped_local_resources():
    clock = MutableClock(datetime(2026, 7, 24, tzinfo=timezone.utc))
    resources = RecordingLocalResources()
    service, _, _ = make_service(
        ScriptedAgent([(RunStatus.FAILED, None)]),
        clock,
        local_resources=resources,
    )

    with pytest.raises(SessionServiceError):
        await service.start_session(
            query="inspect", environment_id="demo", actor_id="actor-1"
        )

    assert len(resources.runs) == 1
    assert resources.runs[0][0] == "s-test"
    assert resources.runs[0][2] is LocalRunCleanupReason.FAILED


@pytest.mark.asyncio
async def test_expiry_coordinator_settles_without_later_session_access():
    clock = MutableClock(datetime(2026, 7, 24, tzinfo=timezone.utc))
    resources = RecordingLocalResources()
    service, _, audit = make_service(
        ScriptedAgent([(RunStatus.COMPLETED, answered())]),
        clock,
        local_resources=resources,
    )
    started = await service.start_session(
        query="inspect", environment_id="demo", actor_id="actor-1"
    )
    clock.value += timedelta(minutes=31)

    claimed = await SessionExpiryCoordinator(service).run_once()

    assert claimed == (started.session_id,)
    assert resources.sessions == [(started.session_id, "session_expired")]
    assert "session_expired" in [record.event for record in audit.records]


@pytest.mark.asyncio
async def test_expiry_coordinator_survives_one_failed_scan():
    class FlakySessions:
        def __init__(self) -> None:
            self.calls = 0
            self.recovered = asyncio.Event()

        async def expire_due_sessions(self):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("transient scan failure")
            self.recovered.set()
            return ()

    sessions = FlakySessions()
    coordinator = SessionExpiryCoordinator(
        sessions,  # type: ignore[arg-type]
        scan_interval_seconds=0.01,
    )
    await coordinator.start()
    try:
        await asyncio.wait_for(sessions.recovered.wait(), timeout=1)
    finally:
        await coordinator.close()

    assert sessions.calls >= 2


@pytest.mark.asyncio
async def test_cancelled_run_settles_only_that_runs_local_resources():
    clock = MutableClock(datetime(2026, 7, 24, tzinfo=timezone.utc))
    resources = RecordingLocalResources()
    agent = ScriptedAgent(
        [
            (RunStatus.COMPLETED, needs_input()),
            (RunStatus.COMPLETED, answered()),
        ]
    )
    agent.continue_gate = asyncio.Event()
    service, _, _ = make_service(agent, clock, local_resources=resources)
    started = await service.start_session(
        query="inspect", environment_id="demo", actor_id="actor-1"
    )
    task = asyncio.create_task(
        service.submit_message(
            session_id=started.session_id,
            user_input="continue",
            actor_id="actor-1",
            expected_revision=started.revision,
        )
    )
    while agent.continue_calls == 0:
        await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(resources.runs) == 2
    assert resources.runs[-1][0] == started.session_id
    assert resources.runs[-1][2] is LocalRunCleanupReason.CANCELLED


@pytest.mark.asyncio
async def test_application_shutdown_rejects_new_turns_and_cancels_active_runs():
    clock = MutableClock(datetime(2026, 7, 24, tzinfo=timezone.utc))
    resources = RecordingLocalResources()
    agent = ScriptedAgent(
        [
            (RunStatus.COMPLETED, needs_input()),
            (RunStatus.COMPLETED, answered()),
        ]
    )
    agent.continue_gate = asyncio.Event()
    service, _, _ = make_service(agent, clock, local_resources=resources)
    started = await service.start_session(
        query="inspect", environment_id="demo", actor_id="actor-1"
    )
    active = asyncio.create_task(
        service.submit_message(
            session_id=started.session_id,
            user_input="continue",
            actor_id="actor-1",
            expected_revision=started.revision,
        )
    )
    while agent.continue_calls == 0:
        await asyncio.sleep(0)

    await service.stop_accepting()
    with pytest.raises(SessionServiceError) as unavailable:
        await service.start_session(
            query="new", environment_id="demo", actor_id="actor-1"
        )
    assert unavailable.value.code is SessionErrorCode.UNAVAILABLE
    await service.cancel_active_runs()

    assert active.cancelled()
    assert len(resources.runs) == 2
    assert resources.runs[-1][0] == started.session_id


@pytest.mark.asyncio
async def test_run_observer_receives_complete_terminal_state_and_budget():
    class Observer:
        def __init__(self):
            self.snapshots = []

        async def observe_session_run(self, snapshot):
            self.snapshots.append(snapshot)

    clock = MutableClock(datetime(2026, 7, 24, tzinfo=timezone.utc))
    observer = Observer()
    service, _, _ = make_service(
        ScriptedAgent([(RunStatus.COMPLETED, answered("done"))]),
        clock,
        run_observer=observer,
    )

    result = await service.start_session(
        query="inspect",
        environment_id="demo",
        actor_id="actor-1",
    )

    assert result.response.answer == "done"
    assert len(observer.snapshots) == 1
    snapshot = observer.snapshots[0]
    assert snapshot["session_id"] == "s-test"
    assert snapshot["run_id"] == result.run_id
    assert snapshot["budget"]["llm_calls"] == 1
    assert snapshot["state"]["response"]["answer"] == "done"


@pytest.mark.asyncio
async def test_budget_stop_returns_safe_response_and_observer_sees_same_state():
    class Observer:
        def __init__(self):
            self.snapshots = []

        async def observe_session_run(self, snapshot):
            self.snapshots.append(snapshot)

    clock = MutableClock(datetime(2026, 7, 24, tzinfo=timezone.utc))
    observer = Observer()
    service, _, _ = make_service(
        ScriptedAgent([(RunStatus.BUDGET_EXCEEDED, None)]),
        clock,
        run_observer=observer,
    )

    result = await service.start_session(
        query="inspect",
        environment_id="demo",
        actor_id="actor-1",
    )

    assert len(observer.snapshots) == 1
    assert result.response.status is FleetOpsResponseStatus.UNABLE_TO_COMPLETE
    assert result.response.error_code == "budget_exceeded"
    assert result.session_status is SessionStatus.OPEN
    snapshot = observer.snapshots[0]
    assert snapshot["status"] == "budget_exceeded"
    assert snapshot["state"]["messages"][0]["content"] == "inspect"
    assert snapshot["state"]["response"]["error_code"] == "budget_exceeded"


@pytest.mark.asyncio
async def test_question_then_continuation_keeps_state_and_links_runs():
    clock = MutableClock(datetime(2026, 7, 24, tzinfo=timezone.utc))
    agent = ScriptedAgent(
        [
            (RunStatus.COMPLETED, needs_input()),
            (RunStatus.COMPLETED, answered("order-service is healthy")),
        ]
    )
    service, repository, audit = make_service(agent, clock)

    first = await service.start_session(
        query="Inspect a service",
        environment_id="demo",
        actor_id="actor-1",
    )
    second = await service.submit_message(
        session_id=first.session_id,
        user_input="order-service",
        actor_id="actor-1",
        expected_revision=first.revision,
    )

    assert first.session_status is SessionStatus.AWAITING_USER_INPUT
    assert second.session_status is SessionStatus.OPEN
    assert first.session_id == second.session_id
    assert first.run_id != second.run_id
    assert (first.revision, second.revision) == (2, 4)
    assert agent.continued_states[0].evidence_refs == ("ev-1",)
    stored = await repository.get(first.session_id)
    assert stored is not None
    assert stored.state.messages[-1].content == "order-service"
    assert stored.run_ids == (first.run_id, second.run_id)
    assert stored.usage.total_runs == 2
    assert stored.usage.total_llm_calls == 2
    assert [record.event for record in audit.records] == [
        "session_created",
        "session_run",
        "session_run",
    ]


@pytest.mark.asyncio
async def test_actor_and_stale_revision_are_rejected_before_agent_call():
    clock = MutableClock(datetime(2026, 7, 24, tzinfo=timezone.utc))
    agent = ScriptedAgent([(RunStatus.COMPLETED, answered())])
    service, _, audit = make_service(agent, clock)
    result = await service.start_session(
        query="hello", environment_id="demo", actor_id="actor-1"
    )

    with pytest.raises(SessionServiceError) as actor_error:
        await service.submit_message(
            session_id=result.session_id,
            user_input="again",
            actor_id="actor-2",
            expected_revision=result.revision,
        )
    with pytest.raises(SessionServiceError) as stale_error:
        await service.submit_message(
            session_id=result.session_id,
            user_input="again",
            actor_id="actor-1",
            expected_revision=result.revision - 1,
        )

    assert actor_error.value.code is SessionErrorCode.ACTOR_MISMATCH
    assert stale_error.value.code is SessionErrorCode.STALE_REVISION
    assert agent.run_calls == 1
    assert agent.continue_calls == 0
    assert [record.event for record in audit.records[-2:]] == [
        "actor_mismatch_rejected",
        "stale_revision_rejected",
    ]


@pytest.mark.asyncio
async def test_concurrent_duplicate_submit_invokes_agent_only_once():
    clock = MutableClock(datetime(2026, 7, 24, tzinfo=timezone.utc))
    agent = ScriptedAgent(
        [
            (RunStatus.COMPLETED, answered()),
            (RunStatus.COMPLETED, answered("continued")),
        ]
    )
    service, _, _ = make_service(agent, clock)
    first = await service.start_session(
        query="hello", environment_id="demo", actor_id="actor-1"
    )
    agent.continue_gate = asyncio.Event()
    active = asyncio.create_task(
        service.submit_message(
            session_id=first.session_id,
            user_input="continue",
            actor_id="actor-1",
            expected_revision=first.revision,
        )
    )
    while agent.continue_calls == 0:
        await asyncio.sleep(0)

    running = await service.get_session(
        session_id=first.session_id,
        actor_id="actor-1",
    )
    with pytest.raises(SessionServiceError) as busy_error:
        await service.submit_message(
            session_id=first.session_id,
            user_input="continue",
            actor_id="actor-1",
            expected_revision=running.revision,
        )

    with pytest.raises(SessionServiceError) as duplicate_error:
        await service.submit_message(
            session_id=first.session_id,
            user_input="continue",
            actor_id="actor-1",
            expected_revision=first.revision,
        )
    agent.continue_gate.set()
    await active

    assert busy_error.value.code is SessionErrorCode.BUSY
    assert duplicate_error.value.code is SessionErrorCode.STALE_REVISION
    assert agent.continue_calls == 1


@pytest.mark.asyncio
async def test_close_expiry_and_failed_sessions_cannot_continue():
    clock = MutableClock(datetime(2026, 7, 24, tzinfo=timezone.utc))
    closed_agent = ScriptedAgent([(RunStatus.COMPLETED, answered())])
    service, _, _ = make_service(closed_agent, clock)
    result = await service.start_session(
        query="hello", environment_id="demo", actor_id="actor-1"
    )
    await service.close_session(
        session_id=result.session_id,
        actor_id="actor-1",
        expected_revision=result.revision,
    )
    with pytest.raises(SessionServiceError) as closed_error:
        await service.submit_message(
            session_id=result.session_id,
            user_input="again",
            actor_id="actor-1",
            expected_revision=result.revision + 1,
        )
    assert closed_error.value.code is SessionErrorCode.CLOSED
    assert closed_agent.continue_calls == 0

    expiring_agent = ScriptedAgent([(RunStatus.COMPLETED, answered())])
    expiring_service, _, expiring_audit = make_service(expiring_agent, clock)
    expiring = await expiring_service.start_session(
        query="hello", environment_id="demo", actor_id="actor-1"
    )
    clock.value += timedelta(minutes=31)
    with pytest.raises(SessionServiceError) as expired_error:
        await expiring_service.submit_message(
            session_id=expiring.session_id,
            user_input="again",
            actor_id="actor-1",
            expected_revision=expiring.revision,
        )
    metadata = await expiring_service.get_session(
        session_id=expiring.session_id,
        actor_id="actor-1",
    )
    assert expired_error.value.code is SessionErrorCode.EXPIRED
    assert expiring_agent.continue_calls == 0
    assert metadata.status is SessionStatus.EXPIRED
    assert metadata.persistence == "in_memory"
    assert metadata.recoverable_after_restart is False
    assert [record.event for record in expiring_audit.records].count(
        "session_expired"
    ) == 1

    failed_agent = ScriptedAgent([(RunStatus.FAILED, None)])
    failed_service, _, _ = make_service(failed_agent, clock)
    with pytest.raises(SessionServiceError) as run_error:
        await failed_service.start_session(
            query="fail", environment_id="demo", actor_id="actor-1"
        )
    failed_metadata = await failed_service.get_session(
        session_id="s-test", actor_id="actor-1"
    )
    assert run_error.value.code is SessionErrorCode.RUN_FAILED
    assert failed_metadata.status is SessionStatus.FAILED
    with pytest.raises(SessionServiceError) as failed_submit:
        await failed_service.submit_message(
            session_id="s-test",
            user_input="retry",
            actor_id="actor-1",
            expected_revision=failed_metadata.revision,
        )
    assert failed_submit.value.code is SessionErrorCode.RUN_FAILED
    await failed_service.close_session(
        session_id="s-test",
        actor_id="actor-1",
        expected_revision=failed_metadata.revision,
    )


@pytest.mark.asyncio
async def test_audit_failure_uses_safe_failure_semantics_and_bounds_agent_calls():
    clock = MutableClock(datetime(2026, 7, 24, tzinfo=timezone.utc))
    before_agent = ScriptedAgent([(RunStatus.COMPLETED, answered())])
    service, _, _ = make_service(
        before_agent,
        clock,
        audit=MemoryAuditPort(fail_on_event="session_created"),
    )

    with pytest.raises(SessionServiceError) as create_error:
        await service.start_session(
            query="secret prompt", environment_id="demo", actor_id="actor-1"
        )

    assert create_error.value.code is SessionErrorCode.RUN_FAILED
    assert str(create_error.value) == "Session run failed"
    assert before_agent.run_calls == 0

    after_agent = ScriptedAgent([(RunStatus.COMPLETED, answered())])
    service, _, _ = make_service(
        after_agent,
        clock,
        audit=MemoryAuditPort(fail_on_event="session_run"),
    )
    with pytest.raises(SessionServiceError) as run_audit_error:
        await service.start_session(
            query="secret prompt", environment_id="demo", actor_id="actor-1"
        )

    assert run_audit_error.value.code is SessionErrorCode.RUN_FAILED
    assert "secret" not in str(run_audit_error.value)
    assert "traceback" not in str(run_audit_error.value).lower()
    assert after_agent.run_calls == 1


@pytest.mark.asyncio
async def test_agent_exception_marks_session_failed_without_exposing_exception():
    class ExplodingAgent:
        run_calls = 0

        async def run(self, request, context):
            del request, context
            self.run_calls += 1
            raise RuntimeError("SSH key and internal traceback")

    clock = MutableClock(datetime(2026, 7, 24, tzinfo=timezone.utc))
    agent = ExplodingAgent()
    service, _, _ = make_service(agent, clock)

    with pytest.raises(SessionServiceError) as caught:
        await service.start_session(
            query="fail", environment_id="demo", actor_id="actor-1"
        )
    metadata = await service.get_session(session_id="s-test", actor_id="actor-1")

    assert caught.value.code is SessionErrorCode.RUN_FAILED
    assert str(caught.value) == "Session run failed"
    assert agent.run_calls == 1
    assert metadata.status is SessionStatus.FAILED


@pytest.mark.asyncio
async def test_approval_requires_typed_api_and_run_b_does_not_regenerate_plan():
    now = datetime(2026, 7, 24, tzinfo=timezone.utc)
    request = pending_plan(now)

    class ApprovalTools:
        approve_calls = 0

        async def approve_plan(self, plan, **kwargs):
            self.approve_calls += 1
            assert plan == request.plan
            approval = ApprovalRecord(
                approval_id="approval-1",
                plan_id=plan.plan_id,
                action_plan_hash=plan.action_plan_hash,
                subject=plan.subject,
                subject_digest="3" * 64,
                actor_id=plan.actor_id,
                environment_id=plan.environment_id,
                session_id=plan.session_id,
                session_revision=plan.session_revision,
                decision=ApprovalDecision.APPROVED,
                decided_at=now,
            )
            authorization = ExecutionAuthorization(
                authorization_id="authorization-1",
                approval_id=approval.approval_id,
                plan_id=plan.plan_id,
                action_plan_hash=plan.action_plan_hash,
                subject=plan.subject,
                subject_digest="3" * 64,
                actor_id=plan.actor_id,
                environment_id=plan.environment_id,
                session_id=plan.session_id,
                session_revision=plan.session_revision,
                issued_at=now,
                expires_at=plan.expires_at,
            )
            return approval, authorization

    class ApprovalAgent:
        def __init__(self):
            self.tools = ApprovalTools()
            self.runtime = SimpleNamespace(tools=self.tools)
            self.run_calls = 0
            self.continue_calls = 0
            self.resume_calls = 0

        async def run(self, original, context):
            self.run_calls += 1
            state = FleetOpsAgentState(
                query=original.query,
                environment_id=original.environment_id,
                messages=(LLMMessage(role=LLMRole.USER, content=original.query),),
                awaiting_approval=request,
                response=FleetOpsResponse(
                    status=FleetOpsResponseStatus.NEEDS_APPROVAL,
                    approval_request=request,
                ),
            )
            context.budget.consume_tool_call()
            return RunOutcome(
                RunStatus.COMPLETED,
                state,
                "await_approval",
                None,
                None,
                context.budget.snapshot(),
            )

        async def continue_turn(self, state, user_input, context):
            del state, user_input, context
            self.continue_calls += 1
            raise AssertionError("natural language must not resume approval")

        async def resume_authorized_plan(self, state, approval, authorization, context):
            del approval, authorization
            self.resume_calls += 1
            completed = state.model_copy(
                update={
                    "awaiting_approval": None,
                    "response": answered("authorized result explained"),
                }
            )
            return RunOutcome(
                RunStatus.COMPLETED,
                completed,
                "respond",
                None,
                None,
                context.budget.snapshot(),
            )

    clock = MutableClock(now)
    agent = ApprovalAgent()
    service, _, audit = make_service(agent, clock)
    first = await service.start_session(
        query="restart the unhealthy service",
        environment_id="demo",
        actor_id="actor-1",
    )
    assert first.session_status is SessionStatus.AWAITING_APPROVAL

    with pytest.raises(SessionServiceError) as natural:
        await service.submit_message(
            session_id="s-test",
            user_input="可以，继续",
            actor_id="actor-1",
            expected_revision=first.revision,
        )
    assert natural.value.code is SessionErrorCode.APPROVAL_REQUIRED

    second = await service.approve_action(
        session_id="s-test",
        plan_id=request.plan_id,
        action_plan_hash=request.action_plan_hash,
        actor_id="actor-1",
        expected_revision=first.revision,
    )

    assert second.session_status is SessionStatus.OPEN
    assert second.response.answer == "authorized result explained"
    assert agent.run_calls == 1
    assert agent.continue_calls == 0
    assert agent.resume_calls == 1
    assert agent.tools.approve_calls == 1
    assert "action_plan_approved" in [record.event for record in audit.records]


@pytest.mark.asyncio
async def test_step_decision_uses_cas_and_workspace_switch_invalidates_plan(tmp_path):
    now = datetime(2026, 7, 24, tzinfo=timezone.utc)
    request = pending_plan(now, with_steps=True)

    class StepTools:
        def __init__(self) -> None:
            assert isinstance(request.subject, RemoteActionPlanSubject)
            self.decisions = request.subject.step_approvals
            self.denied = []

        async def decide_plan_step(self, plan, *, step_id, approved, **scope):
            assert plan.plan_id == request.plan_id
            assert scope["session_revision"] == request.plan.session_revision
            status = (
                StepApprovalStatus.USER_APPROVED
                if approved
                else StepApprovalStatus.USER_REJECTED
            )
            self.decisions = tuple(
                item.model_copy(update={"approval": status})
                if item.step_id == step_id
                else item
                for item in self.decisions
            )
            return request.subject.model_copy(
                update={"step_approvals": self.decisions}
            )

        async def deny_plan(self, plan, **scope):
            self.denied.append((plan, scope))

    class StepAgent:
        def __init__(self) -> None:
            self.tools = StepTools()
            self.runtime = SimpleNamespace(tools=self.tools)

        async def run(self, original, context):
            response = FleetOpsResponse(
                status=FleetOpsResponseStatus.NEEDS_APPROVAL,
                approval_request=request,
            )
            state = FleetOpsAgentState(
                query=original.query,
                environment_id=original.environment_id,
                messages=(LLMMessage(role=LLMRole.USER, content=original.query),),
                awaiting_approval=request,
                response=response,
                workspace_root=context.workspace_root,
            )
            return RunOutcome(
                RunStatus.COMPLETED,
                state,
                "await_approval",
                None,
                None,
                context.budget.snapshot(),
            )

    workspace = tmp_path / "workspace"
    replacement = tmp_path / "replacement"
    workspace.mkdir()
    replacement.mkdir()
    clock = MutableClock(now)
    agent = StepAgent()
    service, repository, audit = make_service(agent, clock)
    first = await service.start_session(
        query="change one step",
        environment_id="demo",
        actor_id="actor-1",
        workspace_root=str(workspace),
    )

    with pytest.raises(SessionServiceError) as pending:
        await service.approve_action(
            session_id=first.session_id,
            plan_id=request.plan_id,
            action_plan_hash=request.action_plan_hash,
            actor_id="actor-1",
            expected_revision=first.revision,
        )
    assert pending.value.code is SessionErrorCode.APPROVAL_MISMATCH
    unchanged = await repository.get(first.session_id)
    assert unchanged is not None
    assert unchanged.status is SessionStatus.AWAITING_APPROVAL
    assert unchanged.revision == first.revision

    update = await service.decide_action_step(
        session_id=first.session_id,
        plan_id=request.plan_id,
        action_plan_hash=request.action_plan_hash,
        step_id="write-1",
        approved=True,
        actor_id="actor-1",
        expected_revision=first.revision,
    )
    assert update.revision == first.revision + 1
    assert (
        update.approval_request.subject.step_approvals[0].approval
        is StepApprovalStatus.USER_APPROVED
    )

    with pytest.raises(SessionServiceError) as stale:
        await service.decide_action_step(
            session_id=first.session_id,
            plan_id=request.plan_id,
            action_plan_hash=request.action_plan_hash,
            step_id="write-1",
            approved=True,
            actor_id="actor-1",
            expected_revision=first.revision,
        )
    assert stale.value.code is SessionErrorCode.STALE_REVISION

    metadata = await service.set_workspace(
        session_id=first.session_id,
        workspace_root=str(replacement),
        actor_id="actor-1",
        expected_revision=update.revision,
    )
    stored = await repository.get(first.session_id)

    assert metadata.revision == update.revision + 1
    assert metadata.status is SessionStatus.OPEN
    assert stored is not None and stored.state is not None
    assert stored.state.workspace_root == str(replacement.resolve())
    assert stored.state.awaiting_approval is None
    assert len(agent.tools.denied) == 1
    assert "action_plan_step_approved" in [record.event for record in audit.records]
    assert "workspace_changed" in [record.event for record in audit.records]
