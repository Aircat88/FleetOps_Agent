from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timedelta, timezone
from io import BytesIO, StringIO, TextIOWrapper
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from fleetops.agents.fleetops.schemas import FleetOpsResponse, FleetOpsResponseStatus
from fleetops.agents.fleetops.plan import TaskPlan, TaskPlanStep
from fleetops.agents.fleetops.session_schemas import (
    SessionApprovalUpdate,
    SessionTurnResult,
)
from fleetops.agents.fleetops.session_store import SessionMode, SessionStatus
from fleetops.application.services.action_plan_service import (
    ActionPlan,
    ApprovalRequest,
    RemoteActionPlanSubject,
    StepApproval,
    StepApprovalStatus,
)
from fleetops.console.cli import PROGRAM_NAME, _parser
from fleetops.console.display import ConsoleIO, ConsoleTracePrinter, ObservedLLM, render_action_plan
from fleetops.console.session import CONSOLE_ACTOR_ID, ConsoleExit, OperatorSession
from fleetops.console.transcript import SessionTranscript
from fleetops.console.view_model import TaskPlanRequested
from fleetops.config.policy import load_policy_config
from fleetops.security.redaction import SecretRedactor
from fleetops.llm.types import (
    FinishReason,
    LLMMessage,
    LLMRequest,
    LLMResponse,
    LLMRole,
    ModelCapabilities,
    TokenUsage,
)
from fleetops.testing.fake_llm import FakeLLM


def _plan() -> ActionPlan:
    now = datetime.now(timezone.utc)
    return ActionPlan(
        plan_id="plan-1",
        created_at=now,
        expires_at=now + timedelta(minutes=10),
        actor_id=CONSOLE_ACTOR_ID,
        session_id="session-1",
        session_revision=2,
        environment_id="demo",
        source_run_id="run-1",
        source_call_id="call-1",
        tool_name="linux_execute_controlled_commands",
        target_ids=("app-01",),
        validated_arguments={
            "goal": "restore order-service",
            "service_id": "order-service",
            "expected_impact": "brief restart",
            "batches": [
                {
                    "batch_id": "canary",
                    "target_ids": ["app-01"],
                    "write_steps": [
                        {
                            "step_id": "restart-app-01",
                            "target_id": "app-01",
                            "command": {
                                "executable": "/usr/bin/exact",
                                "argv": ["command", "--arg"],
                                "elevation": "none",
                            },
                            "timeout_seconds": 10,
                        }
                    ],
                    "verification_steps": [
                        {
                            "kind": "command",
                            "target_id": "app-01",
                            "argv": ["pgrep", "-x", "service"],
                            "assertion": {"expected_exit_status": 0},
                        }
                    ],
                }
            ],
        },
        permission_snapshot={
            "clauses": [
                {
                    "stage": "write",
                    "step_id": "restart-app-01",
                    "working_directory": "/home/fleetops",
                }
            ]
        },
        tool_schema_hash="1" * 64,
        policy_version="policy-v1",
        executor_version="executor-v1",
        policy_rule_ids=("rule-1",),
        action_plan_hash="2" * 64,
        subject=RemoteActionPlanSubject(
            step_approvals=(
                StepApproval(
                    step_id="restart-app-01",
                    batch_id="canary",
                    approval=StepApprovalStatus.USER_APPROVED,
                    actor_id=CONSOLE_ACTOR_ID,
                ),
            )
        ),
    )


def _turn(response: FleetOpsResponse, revision: int) -> SessionTurnResult:
    return SessionTurnResult(
        session_id="session-1",
        revision=revision,
        run_id=f"run-{revision}",
        session_status=SessionStatus.OPEN,
        response=response,
    )


def _task_plan() -> TaskPlan:
    return TaskPlan(
        plan_id="task-plan-1",
        session_id="session-1",
        revision=1,
        goal="Create test01.md",
        workspace_root="D:/workspace",
        steps=(TaskPlanStep(
            step_id="create-test01",
            title="Create test01.md",
            operation_family="workspace.create",
            files=("test01.md",),
            effect_class="write",
            verification="Read test01.md",
        ),),
        created_at=datetime.now(timezone.utc),
    )


class FakeSessions:
    def __init__(self, plan: ActionPlan | None = None) -> None:
        self.revision = 2
        self.plan = plan or _plan()
        self.subject = self.plan.subject
        self.approved = []
        self.step_decisions = []
        self.denied = []
        self.closed = []
        self.started = []

    async def start_session(
        self,
        *,
        query,
        environment_id,
        actor_id,
        workspace_root=None,
        mode,
        machine_scope,
    ):
        self.started.append(
            {
                "query": query,
                "environment_id": environment_id,
                "actor_id": actor_id,
                "workspace_root": workspace_root,
                "mode": mode,
                "machine_scope": machine_scope,
            }
        )
        assert (query, environment_id, actor_id) == (
            "restart order-service",
            "demo",
            CONSOLE_ACTOR_ID,
        )
        return _turn(
            FleetOpsResponse(
                status=FleetOpsResponseStatus.NEEDS_APPROVAL,
                approval_request=ApprovalRequest(
                    plan=self.plan,
                    subject=self.subject,
                ),
            ),
            self.revision,
        )

    async def submit_message(self, **kwargs):
        raise AssertionError(f"unexpected submit: {kwargs}")

    async def approve_action(self, **kwargs):
        self.approved.append(kwargs)
        self.revision += 2
        return _turn(
            FleetOpsResponse(
                status=FleetOpsResponseStatus.ANSWERED,
                answer="controlled execution completed",
            ),
            self.revision,
        )

    async def decide_action_step(self, **kwargs):
        self.step_decisions.append(kwargs)
        status = (
            StepApprovalStatus.USER_APPROVED
            if kwargs["approved"]
            else StepApprovalStatus.USER_REJECTED
        )
        decisions = tuple(
            item.model_copy(update={"approval": status})
            if item.step_id == kwargs["step_id"]
            else item
            for item in self.subject.step_approvals
        )
        self.subject = self.subject.model_copy(
            update={"step_approvals": decisions}
        )
        self.revision += 1
        return SessionApprovalUpdate(
            session_id="session-1",
            revision=self.revision,
            approval_request=ApprovalRequest(
                plan=self.plan,
                subject=self.subject,
            ),
        )

    async def deny_action(self, **kwargs):
        self.denied.append(kwargs)
        self.revision = 3
        return SimpleNamespace(revision=self.revision)

    async def get_session(self, **kwargs):
        return SimpleNamespace(
            revision=self.revision,
            model_dump=lambda **_: {
                "session_id": "session-1",
                "revision": self.revision,
                "persistence": "in_memory",
            },
        )

    async def close_session(self, **kwargs):
        self.closed.append(kwargs)


def test_console_has_one_formal_parser_without_legacy_subcommands():
    parser = _parser()
    args = parser.parse_args(["--environment", "demo"])
    assert parser.prog == PROGRAM_NAME == "fleetops-console"
    assert args.environment == "demo"
    assert args.transcript_dir == Path("conversation_history")
    with pytest.raises(SystemExit):
        parser.parse_args(["chat"])


def test_console_actor_is_the_only_demo_policy_actor():
    policy = load_policy_config(Path("config/policies/demo.yaml"))
    assert policy.allowed_actor_ids == frozenset({CONSOLE_ACTOR_ID})


def test_debug_and_doctor_are_explicit_cli_options():
    parser = _parser()
    assert parser.parse_args(["--debug"]).debug is True
    doctor = parser.parse_args(["doctor", "--online", "--environment", "demo"])
    assert doctor.command == "doctor"
    assert doctor.online is True
    assert doctor.doctor_environment == "demo"


def test_action_plan_renderer_hides_ids_until_details():
    plan = _plan()
    rendered = render_action_plan(plan)
    assert "PERMISSION REQUIRED" in rendered
    assert "[Approved]" in rendered
    assert "/usr/bin/exact command --arg" in rendered
    assert "Verification: pgrep -x service" in rendered
    assert plan.action_plan_hash not in rendered
    assert plan.action_plan_hash in render_action_plan(plan, details=True)


@pytest.mark.asyncio
async def test_operator_session_approves_exact_plan_and_prints_history():
    sessions = FakeSessions()
    stream = StringIO()
    choices = iter(("restart order-service", "/approve", "/history", "/back"))
    io = ConsoleIO(stream, input_fn=lambda _: next(choices))
    result = await OperatorSession(
        SimpleNamespace(sessions=sessions),
        io,
        environment_id="demo",
    ).run()

    assert result is ConsoleExit.PROGRAM
    assert sessions.started[0]["mode"] is SessionMode.APPROVAL_REQUIRED
    assert sessions.started[0]["machine_scope"] == ()
    assert len(sessions.approved) == 1
    approved = sessions.approved[0]
    assert approved["plan_id"] == "plan-1"
    assert approved["action_plan_hash"] == "2" * 64
    assert approved["actor_id"] == CONSOLE_ACTOR_ID
    assert approved["expected_revision"] == 2
    assert sessions.closed == []
    output = stream.getvalue()
    assert "controlled execution completed" in output
    assert "user> restart order-service" in output
    assert "/back is deprecated; use /quit" in output


@pytest.mark.asyncio
async def test_operator_session_denies_exact_plan_without_execution():
    sessions = FakeSessions()
    choices = iter(("restart order-service", "/deny", "/back"))
    result = await OperatorSession(
        SimpleNamespace(sessions=sessions),
        ConsoleIO(StringIO(), input_fn=lambda _: next(choices)),
        environment_id="demo",
    ).run()

    assert result is ConsoleExit.PROGRAM
    assert len(sessions.denied) == 1
    assert sessions.approved == []
    assert sessions.closed == []


@pytest.mark.asyncio
async def test_active_run_queue_item_can_be_moved_back_to_composer():
    session = OperatorSession(
        SimpleNamespace(sessions=FakeSessions()),
        ConsoleIO(StringIO(), input_fn=lambda _: "/quit"),
        environment_id="demo",
    )
    assert await session._handle_active_input("follow-up request") is False
    assert await session._handle_active_input("/edit 1") is False
    assert session._io.state.queue == ()
    assert session._io.state.composer.draft == "follow-up request"


@pytest.mark.asyncio
async def test_task_plan_decision_closes_while_approval_continues():
    entered = asyncio.Event()
    release = asyncio.Event()

    class BlockingSessions:
        calls = 0

        async def approve_task_plan(self, **kwargs):
            del kwargs
            self.calls += 1
            entered.set()
            await release.wait()
            return _turn(FleetOpsResponse(
                status=FleetOpsResponseStatus.ANSWERED,
                answer="created test01.md",
            ), 3)

    services = BlockingSessions()
    io = ConsoleIO(StringIO())
    operator = OperatorSession(
        SimpleNamespace(sessions=services), io, environment_id="demo"
    )
    plan = _task_plan()
    operator._session_id = plan.session_id
    operator._revision = 2
    operator._pending_task_plan = plan
    io.dispatch(TaskPlanRequested(plan))

    approval = asyncio.create_task(operator._approve_task_plan())
    await asyncio.wait_for(entered.wait(), 1)
    assert io.state.decision is None
    assert operator._pending_task_plan is None

    release.set()
    await approval
    assert services.calls == 1


@pytest.mark.asyncio
async def test_failed_task_plan_approval_restores_decision():
    class FailingSessions:
        async def approve_task_plan(self, **kwargs):
            del kwargs
            raise RuntimeError("approval continuation failed")

    io = ConsoleIO(StringIO())
    operator = OperatorSession(
        SimpleNamespace(sessions=FailingSessions()), io, environment_id="demo"
    )
    plan = _task_plan()
    operator._session_id = plan.session_id
    operator._revision = 2
    operator._pending_task_plan = plan
    io.dispatch(TaskPlanRequested(plan))

    with pytest.raises(RuntimeError, match="approval continuation failed"):
        await operator._approve_task_plan()

    assert operator._pending_task_plan == plan
    assert io.state.decision is not None
    assert io.state.decision.value == plan


@pytest.mark.asyncio
async def test_operator_session_records_each_step_decision_before_execution():
    plan = _plan().model_copy(
        update={
            "subject": RemoteActionPlanSubject(
                step_approvals=(
                    StepApproval(
                        step_id="restart-app-01",
                        batch_id="canary",
                        approval=StepApprovalStatus.PENDING,
                    ),
                    StepApproval(
                        step_id="restart-app-02",
                        batch_id="rollout",
                        approval=StepApprovalStatus.PENDING,
                    ),
                )
            )
        }
    )
    sessions = FakeSessions(plan)
    choices = iter(
        (
            "restart order-service",
            "/approve-step 1",
            "/reject-step 2",
            "/approve",
            "/back",
        )
    )
    result = await OperatorSession(
        SimpleNamespace(sessions=sessions),
        ConsoleIO(StringIO(), input_fn=lambda _: next(choices)),
        environment_id="demo",
    ).run()

    assert result is ConsoleExit.PROGRAM
    assert [item["approved"] for item in sessions.step_decisions] == [True, False]
    assert [item["expected_revision"] for item in sessions.step_decisions] == [2, 3]
    assert sessions.approved[0]["expected_revision"] == 4
    assert sessions.closed == []


@pytest.mark.asyncio
async def test_debug_observer_prints_real_llm_boundary():
    stream = StringIO()
    trace = ConsoleTracePrinter(ConsoleIO(stream), debug=True)
    response = LLMResponse(
        text="visible answer",
        usage=TokenUsage(input_tokens=1, output_tokens=1, total_tokens=2),
        finish_reason=FinishReason.STOP,
        model="fake-model",
        latency_ms=1,
    )
    llm = ObservedLLM(
        FakeLLM(
            [response],
            capabilities=ModelCapabilities(True, False, False, None),
        ),
        trace,
    )
    await llm.generate(
        LLMRequest(messages=(LLMMessage(role=LLMRole.USER, content="hello"),))
    )
    output = stream.getvalue()
    assert "LLM REQUEST #1" in output
    assert "LLM RESPONSE #1" in output
    assert '"content": "hello"' not in output
    assert "visible answer" not in output


def test_console_replaces_unencodable_terminal_text_without_failing_the_run():
    target = BytesIO()
    stream = TextIOWrapper(target, encoding="ascii", errors="strict")
    io = ConsoleIO(stream)

    io.write("done ✅")
    io.line(" verified")
    stream.flush()

    assert target.getvalue().decode("ascii").splitlines() == ["done ? verified"]


@pytest.mark.asyncio
async def test_transcript_persists_model_boundaries_when_debug_is_disabled(tmp_path):
    transcript = SessionTranscript(
        tmp_path,
        environment_id="demo",
        debug=False,
        redactor=SecretRedactor(),
    )
    stream = StringIO()
    io = ConsoleIO(stream, transcript=transcript)
    trace = ConsoleTracePrinter(
        io,
        debug=False,
        transcript=transcript,
    )
    response = LLMResponse(
        text="visible answer",
        reasoning_text="provider-visible reasoning",
        usage=TokenUsage(input_tokens=1, output_tokens=1, total_tokens=2),
        finish_reason=FinishReason.STOP,
        model="fake-model",
        latency_ms=1,
    )
    llm = ObservedLLM(
        FakeLLM(
            [response],
            capabilities=ModelCapabilities(True, False, False, None),
        ),
        trace,
    )

    await llm.generate(
        LLMRequest(messages=(LLMMessage(role=LLMRole.USER, content="hello"),))
    )
    transcript.finish("menu")

    assert stream.getvalue() == ""
    records = [
        json.loads(line)
        for line in transcript.path.read_text(encoding="utf-8").splitlines()
    ]
    assert [item["sequence"] for item in records] == list(range(1, len(records) + 1))
    events = {item["event"]: item["data"] for item in records}
    assert events["llm_request"]["request"]["messages"][0]["content"] == "hello"
    assert events["llm_response"]["response"]["reasoning_text"] == (
        "provider-visible reasoning"
    )
    assert events["transcript_finished"]["status"] == "menu"


def test_transcript_redacts_secrets_recursively_at_the_write_boundary(tmp_path):
    explicit = "configured-secret-value"
    private_key = (
        "-----BEGIN PRIVATE KEY-----\nvery-secret-key-material\n"
        "-----END PRIVATE KEY-----"
    )
    transcript = SessionTranscript(
        tmp_path,
        environment_id="demo",
        debug=True,
        redactor=SecretRedactor((explicit,)),
    )
    for event in (
        "user_input",
        "llm_request",
        "llm_response",
        "exception",
        "runtime_event",
        "product_event",
    ):
        transcript.record(
            event,
            {
                "text": explicit,
                "nested": [
                    {"api": "api_key=sk-test-123456"},
                    "Bearer header.payload.signature",
                    "tool.exe --secret=swordfish",
                    private_key,
                ],
            },
        )
    transcript.finish("failed", error=f"failure contained {explicit}")

    persisted = transcript.path.read_text(encoding="utf-8")
    for secret in (
        explicit,
        "sk-test-123456",
        "header.payload.signature",
        "swordfish",
        "very-secret-key-material",
    ):
        assert secret not in persisted
    assert "[REDACTED]" in persisted
