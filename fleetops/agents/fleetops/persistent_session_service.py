"""Public Session command facade backed by the authoritative SQLite Store."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from secrets import token_urlsafe

from fleetops.agent_runtime.run_context import RunContext, RunSpec
from fleetops.agents.fleetops.agent import FleetOpsAgent
from fleetops.agents.fleetops.active_runs import ActiveRunRegistry
from fleetops.agents.fleetops.plan import TaskPlanDecision
from fleetops.agents.fleetops.run_service import PersistentRunCoordinator
from fleetops.agents.fleetops.session_schemas import (
    SessionApprovalUpdate,
    SessionCancelResult,
    SessionErrorCode,
    SessionMetadata,
    SessionReplayEntry,
    SessionResumeResult,
    SessionServiceError,
    SessionTurnResult,
)
from fleetops.agents.fleetops.session_store import (
    SessionMode, SessionPhase, SessionRecord, SessionStatus, SessionStore, SessionUsage,
    SessionStorageUsage,
)
from fleetops.application.ports.artifact import ArtifactStore
from fleetops.application.services.inventory_service import InventoryService
from fleetops.application.services.action_plan_service import (
    ApprovalRequest,
    RemoteActionPlanSubject,
)


class PersistentFleetOpsSessionService:
    def __init__(
        self,
        *,
        agent: FleetOpsAgent,
        store: SessionStore,
        run_spec_factory: Callable[[str], RunSpec],
        context_factory: Callable[[str, RunSpec, str, int, str], RunContext],
        default_workspace_root: Path,
        artifacts: ArtifactStore,
        inventory: InventoryService,
        active_runs: ActiveRunRegistry | None = None,
        idle_ttl: timedelta = timedelta(minutes=30),
    ) -> None:
        self._store = store
        self._agent = agent
        self._run_spec_factory = run_spec_factory
        self._active_runs = active_runs or ActiveRunRegistry()
        self._runs = PersistentRunCoordinator(
            agent=agent,
            store=store,
            context_factory=context_factory,
            active_runs=self._active_runs,
        )
        self._workspace = default_workspace_root.resolve()
        self._artifacts = artifacts
        self._inventory = inventory
        self._idle_ttl = idle_ttl
        self._accepting = True

    async def stop_accepting(self) -> None:
        self._accepting = False

    async def cancel_active_runs(self) -> None:
        await self._active_runs.cancel_all()

    async def cancel_run(
        self, *, session_id: str, actor_id: str
    ) -> SessionCancelResult:
        await self._require(session_id, actor_id, None)
        active = self._active_runs.cancel(session_id)
        if active is None:
            raise SessionServiceError(SessionErrorCode.NO_ACTIVE_RUN)
        return SessionCancelResult(
            session_id=session_id, run_id=active.run_id, cancelled=True
        )

    async def cancel_actor_run(self, *, actor_id: str) -> SessionCancelResult:
        active = self._active_runs.cancel_actor_run(actor_id)
        if active is None:
            raise SessionServiceError(SessionErrorCode.NO_ACTIVE_RUN)
        return SessionCancelResult(
            session_id=active.session_id, run_id=active.run_id, cancelled=True
        )

    async def start_session(
        self,
        *,
        query: str,
        environment_id: str,
        actor_id: str,
        workspace_root: str | None = None,
        mode: SessionMode = SessionMode.APPROVAL_REQUIRED,
        machine_scope: tuple[str, ...] = (),
    ) -> SessionTurnResult:
        self._require_accepting()
        spec = self._run_spec_factory(environment_id)
        now = datetime.now(timezone.utc)
        workspace = Path(workspace_root).resolve() if workspace_root else self._workspace
        if not workspace.is_dir():
            raise ValueError("workspace_root must be an existing directory")
        record = SessionRecord(
            session_id=f"s-{token_urlsafe(24)}", actor_id=actor_id,
            environment_id=environment_id, agent_id=spec.agent_id,
            agent_version=spec.agent_version, workflow_id=spec.workflow_id,
            workflow_version=spec.workflow_version, prompt_version=spec.prompt_version,
            model_id=spec.model_id, tool_names=spec.tool_names,
            policy_version=spec.policy_version, status=SessionStatus.OPEN,
            phase=SessionPhase.DISCUSSION, mode=mode, workspace_root=str(workspace),
            machine_scope=tuple(sorted(set(machine_scope))), scope_revision=1,
            config_revision=1, revision=1, created_at=now, updated_at=now,
            expires_at=now + self._idle_ttl, usage=SessionUsage(),
        )
        await self._store.create_session(record)
        outcome, updated, run_id = await self._runs.execute(
            record, actor_id=actor_id, spec=spec, query=query
        )
        if outcome.state.response is None:
            raise SessionServiceError(SessionErrorCode.RUN_FAILED)
        return SessionTurnResult(
            session_id=record.session_id, revision=updated.revision,
            run_id=run_id,
            session_status=SessionStatus.OPEN, response=outcome.state.response,
        )

    async def submit_message(
        self, *, session_id: str, user_input: str, actor_id: str, expected_revision: int
    ) -> SessionTurnResult:
        self._require_accepting()
        record = await self._require(session_id, actor_id, expected_revision)
        if record.phase in {
            SessionPhase.AWAITING_PLAN_APPROVAL,
            SessionPhase.AWAITING_EFFECT_APPROVAL,
        }:
            raise SessionServiceError(SessionErrorCode.APPROVAL_REQUIRED)
        spec = self._spec(record)
        outcome, updated, run_id = await self._runs.execute(
            record, actor_id=actor_id, spec=spec, query=user_input
        )
        if outcome.state.response is None:
            raise SessionServiceError(SessionErrorCode.RUN_FAILED)
        return SessionTurnResult(
            session_id=session_id, revision=updated.revision, run_id=run_id,
            session_status=SessionStatus.OPEN, response=outcome.state.response,
        )

    async def decide_task_plan(
        self,
        *,
        session_id: str,
        plan_revision: int,
        decision: TaskPlanDecision,
        actor_id: str,
        expected_revision: int,
    ) -> SessionMetadata:
        await self._require(session_id, actor_id, expected_revision)
        decide = getattr(self._store, "decide_task_plan")
        plan = await decide(
            session_id, plan_revision, decision,
            expected_session_revision=expected_revision,
        )
        if plan is None:
            raise SessionServiceError(SessionErrorCode.STALE_REVISION)
        current = await self._store.get_session(session_id)
        assert current is not None
        return self._metadata(current)

    async def approve_task_plan(
        self,
        *,
        session_id: str,
        plan_revision: int,
        actor_id: str,
        expected_revision: int,
    ) -> SessionTurnResult:
        await self._require(session_id, actor_id, expected_revision)
        decide = getattr(self._store, "decide_task_plan")
        plan = await decide(
            session_id, plan_revision, TaskPlanDecision.APPROVE,
            expected_session_revision=expected_revision,
        )
        if plan is None:
            raise SessionServiceError(SessionErrorCode.STALE_REVISION)
        record = await self._store.get_session(session_id)
        assert record is not None
        outcome, updated, run_id = await self._runs.execute(
            record, actor_id=actor_id, spec=self._spec(record),
            query=plan.goal, approved_plan=(plan.plan_id, plan.revision),
        )
        if outcome.state.response is None:
            raise SessionServiceError(SessionErrorCode.RUN_FAILED)
        return SessionTurnResult(
            session_id=session_id, revision=updated.revision, run_id=run_id,
            session_status=SessionStatus.OPEN, response=outcome.state.response,
        )

    async def set_mode(
        self, *, session_id: str, mode: SessionMode, actor_id: str, expected_revision: int
    ) -> SessionMetadata:
        record = await self._require(session_id, actor_id, expected_revision)
        updated = replace(
            record, mode=mode, revision=record.revision + 1,
            updated_at=datetime.now(timezone.utc),
        )
        if not await self._store.compare_and_set_session(updated, expected_revision=record.revision):
            raise SessionServiceError(SessionErrorCode.STALE_REVISION)
        return self._metadata(updated)

    async def approve_action(
        self,
        *,
        session_id: str,
        plan_id: str,
        action_plan_hash: str,
        actor_id: str,
        expected_revision: int,
    ) -> SessionTurnResult:
        record = await self._require(session_id, actor_id, expected_revision)
        if record.phase is not SessionPhase.AWAITING_EFFECT_APPROVAL:
            raise SessionServiceError(SessionErrorCode.APPROVAL_REQUIRED)
        plan = await self._store.get_action_plan(session_id, plan_id)
        if plan is None or plan.action_plan_hash != action_plan_hash:
            raise SessionServiceError(SessionErrorCode.APPROVAL_MISMATCH)
        approval, authorization = await self._agent.tools.approve_plan(
            plan,
            actor_id=actor_id,
            action_plan_hash=action_plan_hash,
            session_revision=plan.session_revision,
        )
        await self._store.update_action_plan(plan, status="approved")
        outcome, updated, run_id = await self._runs.resume_action(
            record,
            actor_id=actor_id,
            spec=self._spec(record),
            plan=plan,
            approval=approval,
            authorization=authorization,
        )
        if outcome.state.response is None:
            raise SessionServiceError(SessionErrorCode.RUN_FAILED)
        await self._store.update_action_plan(plan, status="executed")
        return SessionTurnResult(
            session_id=session_id,
            revision=updated.revision,
            run_id=run_id,
            session_status=SessionStatus.OPEN,
            response=outcome.state.response,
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
        record = await self._require(session_id, actor_id, expected_revision)
        plan = await self._store.get_action_plan(session_id, plan_id)
        if plan is None or plan.action_plan_hash != action_plan_hash:
            raise SessionServiceError(SessionErrorCode.APPROVAL_MISMATCH)
        await self._agent.tools.deny_plan(
            plan,
            actor_id=actor_id,
            action_plan_hash=action_plan_hash,
            session_revision=plan.session_revision,
        )
        await self._store.update_action_plan(plan, status="denied")
        updated = replace(
            record,
            phase=SessionPhase.PLANNING,
            revision=record.revision + 1,
            updated_at=datetime.now(timezone.utc),
        )
        if not await self._store.compare_and_set_session(
            updated, expected_revision=record.revision
        ):
            raise SessionServiceError(SessionErrorCode.STALE_REVISION)
        return self._metadata(updated)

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
        record = await self._require(session_id, actor_id, expected_revision)
        plan = await self._store.get_action_plan(session_id, plan_id)
        if plan is None or plan.action_plan_hash != action_plan_hash:
            raise SessionServiceError(SessionErrorCode.APPROVAL_MISMATCH)
        subject = await self._agent.tools.decide_plan_step(
            plan,
            step_id=step_id,
            approved=approved,
            actor_id=actor_id,
            action_plan_hash=action_plan_hash,
            session_revision=plan.session_revision,
        )
        if not isinstance(subject, RemoteActionPlanSubject):
            raise SessionServiceError(SessionErrorCode.APPROVAL_MISMATCH)
        updated = replace(
            record,
            revision=record.revision + 1,
            updated_at=datetime.now(timezone.utc),
        )
        if not await self._store.compare_and_set_session(
            updated, expected_revision=record.revision
        ):
            raise SessionServiceError(SessionErrorCode.STALE_REVISION)
        return SessionApprovalUpdate(
            session_id=session_id,
            revision=updated.revision,
            approval_request=ApprovalRequest(plan=plan, subject=subject),
        )

    async def set_workspace(
        self, *, session_id: str, workspace_root: str, actor_id: str, expected_revision: int
    ) -> SessionMetadata:
        record = await self._require(session_id, actor_id, expected_revision)
        path = Path(workspace_root).resolve()
        if not path.is_dir():
            raise ValueError("workspace_root must be an existing directory")
        updated = replace(
            record, workspace_root=str(path), scope_revision=record.scope_revision + 1,
            phase=SessionPhase.PLANNING, revision=record.revision + 1,
            updated_at=datetime.now(timezone.utc),
        )
        if not await self._store.compare_and_set_session(updated, expected_revision=record.revision):
            raise SessionServiceError(SessionErrorCode.STALE_REVISION)
        return self._metadata(updated)

    def list_machines(self) -> tuple[dict[str, object], ...]:
        return self._inventory.safe_machine_summaries()

    async def set_machine_scope(
        self,
        *,
        session_id: str,
        machine_ids: tuple[str, ...],
        actor_id: str,
        expected_revision: int,
    ) -> SessionMetadata:
        record = await self._require(session_id, actor_id, expected_revision)
        normalized = tuple(sorted(set(machine_ids)))
        machines = tuple(self._inventory.host(item) for item in normalized)
        config_revision = max(
            (machine.config_revision for machine in machines), default=1
        )
        updated = replace(
            record,
            machine_scope=normalized,
            scope_revision=record.scope_revision + 1,
            config_revision=config_revision,
            phase=SessionPhase.PLANNING,
            revision=record.revision + 1,
            updated_at=datetime.now(timezone.utc),
        )
        if not await self._store.compare_and_set_session(
            updated, expected_revision=record.revision
        ):
            raise SessionServiceError(SessionErrorCode.STALE_REVISION)
        return self._metadata(updated)

    async def get_session(self, *, session_id: str, actor_id: str) -> SessionMetadata:
        record = await self._require(session_id, actor_id, None)
        runs = await self._store.list_runs(session_id)
        return self._metadata(record, run_ids=tuple(item.run_id for item in runs))

    async def list_sessions(self, *, actor_id: str) -> tuple[SessionMetadata, ...]:
        result = []
        for item in await self._store.list_sessions(actor_id):
            runs = await self._store.list_runs(item.session_id)
            result.append(
                self._metadata(item, run_ids=tuple(run.run_id for run in runs))
            )
        return tuple(result)

    async def resume_session(
        self, *, session_id: str, actor_id: str
    ) -> SessionResumeResult:
        record = await self._require(session_id, actor_id, None)
        runs = await self._store.list_runs(session_id)
        messages = await self._store.list_messages(session_id)
        tool_calls = await self._store.list_tool_calls(session_id)
        task_plan = None
        approval_request = None
        if record.phase is SessionPhase.AWAITING_PLAN_APPROVAL:
            task_plan = await self._store.get_task_plan(session_id)
        elif record.phase is SessionPhase.AWAITING_EFFECT_APPROVAL:
            pending = await self._store.get_pending_action_plan(session_id)
            if pending is not None:
                plan, state = pending
                approval_request = ApprovalRequest(
                    plan=plan, subject=state.subject
                )
        return SessionResumeResult(
            metadata=self._metadata(
                record, run_ids=tuple(item.run_id for item in runs)
            ),
            replay=self._session_replay(messages, tool_calls),
            task_plan=task_plan,
            approval_request=approval_request,
        )

    @staticmethod
    def _session_replay(messages, tool_calls) -> tuple[SessionReplayEntry, ...]:
        projected: list[tuple[datetime, int, dict[str, object]]] = []
        for message in messages:
            if message.kind.value != "text" or message.role.value not in {
                "user", "assistant",
            }:
                continue
            if not message.content:
                continue
            projected.append((
                message.created_at,
                message.sequence,
                {
                    "entry_id": message.message_id,
                    "run_id": message.run_id,
                    "kind": message.role.value,
                    "content": message.content,
                    "created_at": message.created_at,
                },
            ))
        terminal = {"completed", "error", "interrupted", "unknown"}
        for call in tool_calls:
            if call.status.value not in terminal:
                continue
            summary: dict[str, object] = {
                "effect_kind": call.effect_kind,
                "artifact_ids": list(call.artifact_ids),
            }
            source = call.result if call.result is not None else call.error
            if source is not None:
                for key in (
                    "summary", "path", "target_id", "exit_status", "status",
                    "lines_added", "lines_deleted", "truncated",
                ):
                    value = source.get(key)
                    if isinstance(value, (str, int, float, bool)) or value is None:
                        summary[key] = value
            created_at = call.completed_at or call.started_at or call.created_at
            projected.append((
                created_at,
                1_000_000,
                {
                    "entry_id": call.part_id,
                    "run_id": call.source_run_id,
                    "kind": "tool",
                    "tool_name": call.tool_name,
                    "tool_status": call.status.value,
                    "tool_summary": summary,
                    "created_at": created_at,
                },
            ))
        projected.sort(key=lambda item: (item[0], item[1], str(item[2]["entry_id"])))
        return tuple(
            SessionReplayEntry(sequence=index, **value)
            for index, (_, _, value) in enumerate(projected, start=1)
        )

    async def get_storage_usage(
        self, *, session_id: str, actor_id: str
    ) -> SessionStorageUsage:
        await self._require(session_id, actor_id, None)
        return await self._store.get_storage_usage(session_id)

    async def export_session(
        self, *, session_id: str, actor_id: str, destination: Path
    ) -> Path:
        await self._require(session_id, actor_id, None)
        snapshot = await self._store.export_session_snapshot(session_id)
        if snapshot is None:
            raise SessionServiceError(SessionErrorCode.NOT_FOUND)
        export_root = destination.expanduser().resolve() / session_id
        export_root.mkdir(parents=True, exist_ok=True)
        await self._artifacts.export_session(session_id, export_root / "artifacts")
        snapshot_path = export_root / "session.json"
        await asyncio.to_thread(
            snapshot_path.write_text,
            json.dumps(snapshot, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return snapshot_path

    async def cleanup_session_data(
        self,
        *,
        session_id: str,
        actor_id: str,
        expected_revision: int,
    ) -> SessionStorageUsage:
        record = await self._store.get_session(session_id)
        if record is None:
            raise SessionServiceError(SessionErrorCode.NOT_FOUND)
        if record.actor_id != actor_id:
            raise SessionServiceError(SessionErrorCode.ACTOR_MISMATCH)
        usage = await self._store.get_storage_usage(session_id)
        keys = await self._store.prepare_session_cleanup(
            session_id, expected_revision=expected_revision
        )
        if keys is None:
            raise SessionServiceError(SessionErrorCode.STALE_REVISION)
        await self._artifacts.delete_session(session_id)
        if not await self._store.finalize_session_cleanup(session_id):
            raise RuntimeError("Session cleanup could not be finalized")
        return usage

    async def close_session(
        self, *, session_id: str, actor_id: str, expected_revision: int
    ) -> None:
        record = await self._require(session_id, actor_id, expected_revision)
        updated = replace(
            record, status=SessionStatus.CLOSED, revision=record.revision + 1,
            updated_at=datetime.now(timezone.utc),
        )
        if not await self._store.compare_and_set_session(updated, expected_revision=record.revision):
            raise SessionServiceError(SessionErrorCode.STALE_REVISION)

    async def expire_due_sessions(self) -> tuple[str, ...]:
        expired = []
        now = datetime.now(timezone.utc)
        for record in await self._store.list_sessions():
            if record.status is SessionStatus.OPEN and record.expires_at <= now:
                updated = replace(record, status=SessionStatus.EXPIRED, revision=record.revision + 1, updated_at=now)
                if await self._store.compare_and_set_session(updated, expected_revision=record.revision):
                    expired.append(record.session_id)
        return tuple(expired)

    async def _require(
        self, session_id: str, actor_id: str, revision: int | None
    ) -> SessionRecord:
        record = await self._store.get_session(session_id)
        if record is None:
            raise SessionServiceError(SessionErrorCode.NOT_FOUND)
        if record.actor_id != actor_id:
            raise SessionServiceError(SessionErrorCode.ACTOR_MISMATCH)
        if revision is not None and record.revision != revision:
            raise SessionServiceError(SessionErrorCode.STALE_REVISION)
        if record.status in {SessionStatus.CLOSED, SessionStatus.EXPIRED}:
            raise SessionServiceError(SessionErrorCode.CLOSED)
        return record

    @staticmethod
    def _spec(record: SessionRecord) -> RunSpec:
        return RunSpec(
            agent_id=record.agent_id, agent_version=record.agent_version,
            workflow_id=record.workflow_id, workflow_version=record.workflow_version,
            environment_id=record.environment_id, model_id=record.model_id,
            tool_names=record.tool_names, prompt_version=record.prompt_version,
            policy_version=record.policy_version,
        )

    @staticmethod
    def _metadata(
        record: SessionRecord, *, run_ids: tuple[str, ...] = ()
    ) -> SessionMetadata:
        return SessionMetadata(
            session_id=record.session_id, actor_id=record.actor_id,
            environment_id=record.environment_id, agent_id=record.agent_id,
            agent_version=record.agent_version, workflow_id=record.workflow_id,
            workflow_version=record.workflow_version, prompt_version=record.prompt_version,
            model_id=record.model_id, tool_names=record.tool_names,
            policy_version=record.policy_version,
            status=record.status,
            revision=record.revision, run_ids=run_ids, created_at=record.created_at,
            updated_at=record.updated_at, expires_at=record.expires_at,
            usage=record.usage,
            persistence="sqlite", recoverable_after_restart=True,
            phase=record.phase.value, mode=record.mode.value,
            workspace_root=record.workspace_root,
            machine_scope=record.machine_scope,
            scope_revision=record.scope_revision,
        )

    def _require_accepting(self) -> None:
        if not self._accepting:
            raise SessionServiceError(SessionErrorCode.UNAVAILABLE)
