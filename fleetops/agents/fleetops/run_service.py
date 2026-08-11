"""Persistent Run claim, Agent invocation, and fact projection."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timezone
from uuid import uuid4

from fleetops.agent_runtime.run_context import RunContext, RunSpec
from fleetops.agent_runtime.workflow.types import RunOutcome
from fleetops.agents.fleetops.agent import FleetOpsAgent
from fleetops.agents.fleetops.active_runs import ActiveRunRegistry
from fleetops.agents.fleetops.session_store import (
    MessageKind, MessageRecord, MessageRole, RunRecord, RunStatus,
    SessionPhase, SessionRecord, SessionStatus, SessionStore,
)
from fleetops.agents.fleetops.state import FleetOpsAgentState
from fleetops.llm.types import LLMMessage, LLMRole
from fleetops.application.services.action_plan_service import (
    ActionPlan,
    ApprovalRecord,
    ApprovalRequest,
    ExecutionAuthorization,
)


_CANCELLED_ASSISTANT_CONTENT = (
    "[This request was cancelled by the user and must not be continued.]"
)
_CANCELLED_ASSISTANT_PROTOCOL = {
    "error": {"code": "run_cancelled", "name": "RunCancelledError"}
}


class PersistentRunCoordinator:
    def __init__(
        self,
        *,
        agent: FleetOpsAgent,
        store: SessionStore,
        context_factory: Callable[[str, RunSpec, str, int, str], RunContext],
        active_runs: ActiveRunRegistry,
    ) -> None:
        self._agent = agent
        self._store = store
        self._context_factory = context_factory
        self._active_runs = active_runs

    async def execute(
        self,
        session: SessionRecord,
        *,
        actor_id: str,
        spec: RunSpec,
        query: str,
        approved_plan: tuple[str, int] | None = None,
    ) -> tuple[RunOutcome[FleetOpsAgentState], SessionRecord, str]:
        now = datetime.now(timezone.utc)
        run_id = f"r-{uuid4().hex}"
        run = RunRecord(
            run_id=run_id, session_id=session.session_id, trigger="user_message",
            status=RunStatus.RUNNING, model_id=spec.model_id,
            agent_snapshot={"id": spec.agent_id, "version": spec.agent_version},
            workflow_snapshot={"id": spec.workflow_id, "version": spec.workflow_version},
            prompt_snapshot={"version": spec.prompt_version},
            toolset_snapshot={"names": spec.tool_names},
            policy_snapshot={"version": spec.policy_version},
            started_at=now, completed_at=None,
        )
        if not await self._store.claim_run(run, expected_session_revision=session.revision):
            raise RuntimeError("Session already has an active Run or its revision is stale")
        claimed = await self._store.get_session(session.session_id)
        assert claimed is not None
        context = self._context_factory(
            actor_id, spec, session.session_id, claimed.revision, run_id
        )
        context.workspace_root = session.workspace_root
        self._active_runs.register(
            session.session_id, run_id, actor_id, context.cancellation
        )
        existing = await self._store.list_messages(session.session_id)
        history = _llm_messages(existing)
        if approved_plan is None:
            await self._append_trigger_message(
                session.session_id, run_id, MessageRole.USER, query
            )
        try:
            if approved_plan is not None:
                state = FleetOpsAgentState(
                    query=query, environment_id=session.environment_id,
                    messages=history, workspace_root=session.workspace_root,
                )
                outcome = await self._agent.resume_task_plan(
                    state, plan_id=approved_plan[0], plan_revision=approved_plan[1],
                    context=context,
                )
            elif history:
                state = FleetOpsAgentState(
                    query=query, environment_id=session.environment_id,
                    messages=history, workspace_root=session.workspace_root,
                )
                outcome = await self._agent.continue_turn(state, query, context)
            else:
                from fleetops.agents.fleetops.schemas import FleetOpsRequest
                outcome = await self._agent.run(
                    FleetOpsRequest(query=query, environment_id=session.environment_id),
                    context,
                )
            finished = replace(
                run, status=RunStatus.COMPLETED, completed_at=datetime.now(timezone.utc),
                llm_calls=outcome.budget.llm_calls,
                tool_calls=outcome.budget.tool_calls,
                input_tokens=context.usage.input_tokens,
                output_tokens=context.usage.output_tokens,
                cached_tokens=context.usage.cached_tokens,
                llm_latency_ms=context.usage.llm_latency_ms,
                tool_latency_ms=context.usage.tool_latency_ms,
            )
            if not await self._store.finish_run(finished):
                raise RuntimeError("Run terminal state could not be committed")
            self._active_runs.unregister(session.session_id, run_id)
        except BaseException:
            cancelled = context.cancellation.is_cancelled
            await self._store.finish_run(
                replace(
                    run,
                    status=(
                        RunStatus.CANCELLED
                        if cancelled
                        else RunStatus.INTERRUPTED
                    ),
                    completed_at=datetime.now(timezone.utc),
                    cancel_reason="user_requested" if cancelled else None,
                )
            )
            if cancelled:
                await self._append_cancelled_assistant_message(
                    session.session_id, run_id
                )
            self._active_runs.unregister(session.session_id, run_id)
            await self._restore_open_session(session.session_id)
            raise

        current = await self._store.get_session(session.session_id)
        assert current is not None
        phase = _response_phase(outcome.state.response)
        updated = replace(
            current,
            status=SessionStatus.OPEN,
            phase=phase,
            revision=current.revision + 1,
            updated_at=datetime.now(timezone.utc),
        )
        if not await self._store.compare_and_set_session(
            updated, expected_revision=current.revision
        ):
            raise RuntimeError("Session completion CAS failed")
        return outcome, updated, run_id

    async def resume_action(
        self,
        session: SessionRecord,
        *,
        actor_id: str,
        spec: RunSpec,
        plan: ActionPlan,
        approval: ApprovalRecord,
        authorization: ExecutionAuthorization,
    ) -> tuple[RunOutcome[FleetOpsAgentState], SessionRecord, str]:
        now = datetime.now(timezone.utc)
        run_id = f"r-{uuid4().hex}"
        run = RunRecord(
            run_id=run_id,
            session_id=session.session_id,
            trigger="effect_approval",
            status=RunStatus.RUNNING,
            model_id=spec.model_id,
            agent_snapshot={"id": spec.agent_id, "version": spec.agent_version},
            workflow_snapshot={
                "id": spec.workflow_id,
                "version": spec.workflow_version,
            },
            prompt_snapshot={"version": spec.prompt_version},
            toolset_snapshot={"names": spec.tool_names},
            policy_snapshot={"version": spec.policy_version},
            started_at=now,
            completed_at=None,
        )
        if not await self._store.claim_run(
            run, expected_session_revision=session.revision
        ):
            raise RuntimeError(
                "Session already has an active Run or its revision is stale"
            )
        claimed = await self._store.get_session(session.session_id)
        assert claimed is not None
        context = self._context_factory(
            actor_id, spec, session.session_id, claimed.revision, run_id
        )
        context.workspace_root = session.workspace_root
        self._active_runs.register(
            session.session_id, run_id, actor_id, context.cancellation
        )
        state = FleetOpsAgentState(
            query=str(plan.validated_arguments.get("goal", plan.tool_name)),
            environment_id=session.environment_id,
            messages=_llm_messages(
                await self._store.list_messages(session.session_id)
            ),
            workspace_root=session.workspace_root,
            awaiting_approval=ApprovalRequest(plan=plan, subject=plan.subject),
        )
        try:
            outcome = await self._agent.resume_authorized_plan(
                state, approval, authorization, context
            )
            finished = replace(
                run,
                status=RunStatus.COMPLETED,
                completed_at=datetime.now(timezone.utc),
                llm_calls=outcome.budget.llm_calls,
                tool_calls=outcome.budget.tool_calls,
                input_tokens=context.usage.input_tokens,
                output_tokens=context.usage.output_tokens,
                cached_tokens=context.usage.cached_tokens,
                llm_latency_ms=context.usage.llm_latency_ms,
                tool_latency_ms=context.usage.tool_latency_ms,
            )
            if not await self._store.finish_run(finished):
                raise RuntimeError("Run terminal state could not be committed")
            self._active_runs.unregister(session.session_id, run_id)
        except BaseException:
            cancelled = context.cancellation.is_cancelled
            await self._store.finish_run(
                replace(
                    run,
                    status=(
                        RunStatus.CANCELLED
                        if cancelled
                        else RunStatus.INTERRUPTED
                    ),
                    completed_at=datetime.now(timezone.utc),
                    cancel_reason="user_requested" if cancelled else None,
                )
            )
            if cancelled:
                await self._append_cancelled_assistant_message(
                    session.session_id, run_id
                )
            self._active_runs.unregister(session.session_id, run_id)
            await self._restore_open_session(session.session_id)
            raise
        current = await self._store.get_session(session.session_id)
        assert current is not None
        updated = replace(
            current,
            status=SessionStatus.OPEN,
            phase=_response_phase(outcome.state.response),
            revision=current.revision + 1,
            updated_at=datetime.now(timezone.utc),
        )
        if not await self._store.compare_and_set_session(
            updated, expected_revision=current.revision
        ):
            raise RuntimeError("Session completion CAS failed")
        return outcome, updated, run_id

    async def _append_trigger_message(
        self,
        session_id: str,
        run_id: str,
        role: MessageRole,
        content: str,
    ) -> None:
        sequence = len(await self._store.list_messages(session_id)) + 1
        await self._store.append_message(
            MessageRecord(
                message_id=f"m-{uuid4().hex}",
                session_id=session_id,
                run_id=run_id,
                sequence=sequence,
                role=role,
                kind=MessageKind.TEXT,
                content=content,
                protocol={},
                coverage_start_message_id=None,
                coverage_end_message_id=None,
                tail_start_message_id=None,
                created_at=datetime.now(timezone.utc),
            )
        )

    async def _append_cancelled_assistant_message(
        self, session_id: str, run_id: str
    ) -> None:
        sequence = len(await self._store.list_messages(session_id)) + 1
        await self._store.append_message(
            MessageRecord(
                message_id=f"m-{uuid4().hex}",
                session_id=session_id,
                run_id=run_id,
                sequence=sequence,
                role=MessageRole.ASSISTANT,
                kind=MessageKind.TEXT,
                content=_CANCELLED_ASSISTANT_CONTENT,
                protocol=_CANCELLED_ASSISTANT_PROTOCOL,
                coverage_start_message_id=None,
                coverage_end_message_id=None,
                tail_start_message_id=None,
                created_at=datetime.now(timezone.utc),
            )
        )

    async def _restore_open_session(self, session_id: str) -> None:
        current = await self._store.get_session(session_id)
        if current is None or current.status is not SessionStatus.RUNNING:
            return
        updated = replace(
            current,
            status=SessionStatus.OPEN,
            revision=current.revision + 1,
            updated_at=datetime.now(timezone.utc),
        )
        await self._store.compare_and_set_session(
            updated, expected_revision=current.revision
        )


def _llm_messages(records: tuple[MessageRecord, ...]) -> tuple[LLMMessage, ...]:
    tool_results: dict[str, list[int]] = {}
    plan_call_ids: set[str] = set()
    for index, record in enumerate(records):
        tool_call_id = record.protocol.get("tool_call_id")
        if isinstance(tool_call_id, str):
            tool_results.setdefault(tool_call_id, []).append(index)
        calls = tuple(record.protocol.get("tool_calls", ()))
        for call in calls:
            if isinstance(call, dict) and call.get("name") == "fleetops_present_plan":
                call_id = call.get("id")
                if isinstance(call_id, str):
                    plan_call_ids.add(call_id)
    resumed_results = {
        call_id: positions[-1]
        for call_id, positions in tool_results.items()
        if len(positions) > 1
    }
    result = []
    for index, record in enumerate(records):
        if record.kind is MessageKind.COMPACTION:
            continue
        calls = tuple(record.protocol.get("tool_calls", ()))
        tool_call_id = record.protocol.get("tool_call_id")
        if (
            isinstance(tool_call_id, str)
            and tool_call_id in resumed_results
            and index != resumed_results[tool_call_id]
        ):
            continue
        if isinstance(tool_call_id, str) and tool_call_id in plan_call_ids:
            continue
        if calls and all(
            isinstance(call, dict)
            and call.get("name") == "fleetops_present_plan"
            for call in calls
        ):
            continue
        result.append(
            LLMMessage(
                role=LLMRole(record.role.value),
                content=record.content,
                tool_calls=calls,
                tool_call_id=record.protocol.get("tool_call_id"),
            )
        )
    return tuple(result)


def _response_phase(response) -> SessionPhase:
    if response is None:
        return SessionPhase.DISCUSSION
    return {
        "needs_plan_approval": SessionPhase.AWAITING_PLAN_APPROVAL,
        "needs_approval": SessionPhase.AWAITING_EFFECT_APPROVAL,
        "needs_user_input": SessionPhase.AWAITING_USER_INPUT,
    }.get(response.status.value, SessionPhase.DISCUSSION)
