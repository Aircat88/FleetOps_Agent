"""Public Session command facade backed by the authoritative SQLite Store."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from secrets import token_urlsafe

from fleetops.agent_runtime.run_context import RunContext, RunSpec
from fleetops.agents.fleetops.agent import FleetOpsAgent
from fleetops.agents.fleetops.active_runs import ActiveRunRegistry
from fleetops.agents.fleetops.run_service import PersistentRunCoordinator
from fleetops.agents.fleetops.session_schemas import (
    SessionCancelResult,
    SessionCompactionResult,
    SessionErrorCode,
    SessionMetadata,
    SessionReplayEntry,
    SessionResumeResult,
    SessionServiceError,
    SessionTurnResult,
)
from fleetops.agents.fleetops.session_store import (
    MessageKind, MessageRecord, MessageRole, RunStatus, SessionMode, SessionPhase,
    SessionRecord, SessionStatus, SessionStore, SessionUsage,
    SessionStorageUsage,
)
from fleetops.agents.fleetops.tool_calls import DispatchPhase, ToolCallStatus
from fleetops.application.ports.artifact import ArtifactStore
from fleetops.application.ports.redaction import Redactor
from fleetops.application.services.change_ledger import ChangeLedger, append_tool_result
from fleetops.application.services.inventory_service import InventoryService
from fleetops.application.services.managed_host_service import (
    ManagedHostService,
    ManagedHostServiceError,
)
from fleetops.application.managed_host_contracts import (
    Phase10ApiErrorCode,
    ServerScopeSnapshot,
    SessionServerScopeUpdateRequest,
)
from fleetops.application.services.interaction_service import (
    InteractionConflict,
    InteractionService,
    InteractionStatus,
)
from fleetops.infrastructure.attachments.resolver import AttachmentResolver
from fleetops.domain.project import ProjectRecord, ProjectStatus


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
        inventory: InventoryService | None = None,
        managed_hosts: ManagedHostService | None = None,
        active_runs: ActiveRunRegistry | None = None,
        model_ids: tuple[str, ...] = (),
        model_default: Callable[[], str | None] | None = None,
        model_available: Callable[[str], bool] | None = None,
        run_model_snapshot: Callable[[str, str], Awaitable[None]] | None = None,
        redactor: Redactor | None = None,
        idle_ttl: timedelta = timedelta(minutes=30),
        attachment_resolver: AttachmentResolver | None = None,
        scope_disconnector: Callable[[str], Awaitable[None]] | None = None,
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
            attachment_resolver=attachment_resolver,
            run_model_snapshot=run_model_snapshot,
        )
        self._workspace = default_workspace_root.resolve()
        self._artifacts = artifacts
        if inventory is None and managed_hosts is None:
            raise ValueError("a managed-host directory is required")
        self._inventory = inventory
        self._managed_hosts = managed_hosts
        self._idle_ttl = idle_ttl
        self._accepting = True
        self._interactions = InteractionService(store)
        self._model_ids = model_ids
        self._model_default = model_default
        self._model_available = model_available
        self._redactor = redactor
        self._scope_disconnector = scope_disconnector

    def set_scope_disconnector(
        self, disconnector: Callable[[str], Awaitable[None]]
    ) -> None:
        self._scope_disconnector = disconnector

    async def stop_accepting(self) -> None:
        self._accepting = False

    async def cancel_active_runs(self) -> None:
        await self._active_runs.cancel_all()

    async def cancel_run(
        self, *, session_id: str, actor_id: str
    ) -> SessionCancelResult:
        await self._require(session_id, actor_id, None)
        active = self._active_runs.get(session_id)
        if active is None:
            raise SessionServiceError(SessionErrorCode.NO_ACTIVE_RUN)
        # The process-local token aborts LLM/Tool tasks immediately; the store
        # transaction closes Run, Interaction, ToolCall and Session state as a
        # single durable transition.
        if not await self._store.cancel_run_with_interaction_cleanup(
            session_id, active.run_id, actor_id, "user_requested"
        ):
            raise SessionServiceError(SessionErrorCode.NO_ACTIVE_RUN)
        # Cancel the in-process token after the durable transition so the task
        # cannot win a race and overwrite the Run before Interaction cleanup.
        active.cancellation.cancel()
        return SessionCancelResult(
            session_id=session_id, run_id=active.run_id, cancelled=True
        )

    async def cancel_actor_run(self, *, actor_id: str) -> SessionCancelResult:
        active = self._active_runs.get_actor(actor_id)
        if active is None:
            raise SessionServiceError(SessionErrorCode.NO_ACTIVE_RUN)
        if not await self._store.cancel_run_with_interaction_cleanup(
            active.session_id, active.run_id, actor_id, "user_requested"
        ):
            raise SessionServiceError(SessionErrorCode.NO_ACTIVE_RUN)
        active.cancellation.cancel()
        return SessionCancelResult(
            session_id=active.session_id, run_id=active.run_id, cancelled=True
        )

    async def start_session(
        self,
        *,
        query: str,
        environment_id: str,
        actor_id: str,
        project_id: str,
        mode: SessionMode = SessionMode.APPROVAL_REQUIRED,
        machine_scope: tuple[str, ...] = (),
        model_id: str | None = None,
    ) -> SessionTurnResult:
        record = await self._create_session_record(
            environment_id=environment_id,
            actor_id=actor_id,
            mode=mode,
            machine_scope=machine_scope,
            model_id=model_id,
            project_id=project_id,
        )
        spec = await self._resolve_execution_spec(record, actor_id=actor_id)
        try:
            outcome, updated, run = await self._runs.execute(
                record, actor_id=actor_id, spec=spec, query=query
            )
        except Exception as exc:
            if str(exc) == "attachment_unsupported":
                raise SessionServiceError(SessionErrorCode.ATTACHMENT_UNSUPPORTED) from exc
            if str(exc).startswith(("preparation_", "attachment_resolver_", "attachment_not_found")):
                raise SessionServiceError(SessionErrorCode.ATTACHMENT_PREPARATION_FAILED) from exc
            raise SessionServiceError(SessionErrorCode.RUN_FAILED) from exc
        if outcome.state.response is None:
            raise SessionServiceError(SessionErrorCode.RUN_FAILED)
        return SessionTurnResult(
            session_id=record.session_id, revision=updated.revision,
            run_id=run.run_id,
            session_status=SessionStatus.OPEN, response=outcome.state.response, run=run,
        )

    async def create_session(
        self,
        *,
        environment_id: str,
        actor_id: str,
        project_id: str,
        mode: SessionMode = SessionMode.APPROVAL_REQUIRED,
        machine_scope: tuple[str, ...] = (),
        model_id: str | None = None,
    ) -> SessionMetadata:
        """Create an empty recoverable Session without starting a Run."""
        record = await self._create_session_record(
            environment_id=environment_id,
            actor_id=actor_id,
            mode=mode,
            machine_scope=machine_scope,
            model_id=model_id,
            project_id=project_id,
        )
        return self._metadata(record)

    async def _create_session_record(
        self,
        *,
        environment_id: str,
        actor_id: str,
        mode: SessionMode,
        machine_scope: tuple[str, ...],
        model_id: str | None,
        project_id: str,
    ) -> SessionRecord:
        self._require_accepting()
        spec = self._run_spec_factory(environment_id)
        selected_model = model_id or (
            self._model_default() if self._model_default is not None else None
        ) or spec.model_id
        if self._model_default is not None and self._model_default() is None:
            raise SessionServiceError(SessionErrorCode.MODEL_CONFIGURATION_REQUIRED)
        if not self._is_model_available(selected_model):
            raise SessionServiceError(SessionErrorCode.MODEL_UNAVAILABLE)
        now = datetime.now(timezone.utc)
        project = await self._store.get_project(project_id)
        if project is None or project.actor_id != actor_id:
            raise SessionServiceError(SessionErrorCode.PROJECT_NOT_FOUND)
        if project.status is ProjectStatus.ARCHIVED:
            raise SessionServiceError(SessionErrorCode.PROJECT_ARCHIVED)
        workspace = Path(project.workspace_root)
        if not workspace.is_dir():
            raise ValueError("workspace_root must be an existing directory")
        record = SessionRecord(
            session_id=f"s-{token_urlsafe(24)}", actor_id=actor_id,
            environment_id=environment_id, agent_id=spec.agent_id,
            agent_version=spec.agent_version, workflow_id=spec.workflow_id,
            workflow_version=spec.workflow_version, prompt_version=spec.prompt_version,
            model_id=selected_model, tool_names=spec.tool_names,
            policy_version=spec.policy_version, status=SessionStatus.OPEN,
            phase=SessionPhase.DISCUSSION, mode=mode, workspace_root=str(workspace),
            machine_scope=(), scope_revision=1,
            config_revision=1, revision=1, created_at=now, updated_at=now,
            expires_at=now + self._idle_ttl, usage=SessionUsage(),
            project_id=project_id,
        )
        await self._store.create_session(record)
        if self._managed_hosts is not None:
            try:
                scope = await self._managed_hosts.freeze_session_scope(
                    record.session_id, project_id
                )
            except Exception:
                # The Session cannot run if its authoritative server scope was not frozen.
                await self._store.close_session(
                    record.session_id, actor_id=actor_id, expected_revision=record.revision
                )
                raise
            updated = replace(
                record, scope_revision=scope.revision,
                revision=record.revision + 1, updated_at=datetime.now(timezone.utc),
            )
            if not await self._store.compare_and_set_session(
                updated, expected_revision=record.revision
            ):
                raise RuntimeError("Session scope could not be linked to the new Session")
            return updated
        if machine_scope:
            # This compatibility branch only supports existing pre-Phase 10 unit fixtures.
            record = replace(record, machine_scope=tuple(sorted(set(machine_scope))))
            if not await self._store.compare_and_set_session(record, expected_revision=record.revision):
                raise RuntimeError("Legacy session scope could not be saved")
        return record

    async def submit_message(
        self, *, session_id: str, user_input: str, actor_id: str, expected_revision: int,
        selected_skill_ids: tuple[str, ...] = (),
        attachment_ids: tuple[str, ...] = (),
    ) -> SessionTurnResult:
        self._require_accepting()
        record, spec = await self._execution_record(
            session_id=session_id,
            actor_id=actor_id,
            expected_revision=expected_revision,
        )
        if record.phase is SessionPhase.AWAITING_INTERACTION:
            raise SessionServiceError(SessionErrorCode.APPROVAL_REQUIRED)
        effective_input = user_input if user_input.strip() else "Please analyze the attached file(s)."
        try:
            outcome, updated, run = await self._runs.execute(
                record, actor_id=actor_id, spec=spec, query=effective_input,
                selected_skill_ids=selected_skill_ids,
                attachment_ids=attachment_ids,
            )
        except ValueError as exc:
            if str(exc) == "selected_skill_limit_exceeded":
                raise SessionServiceError(SessionErrorCode.SELECTED_SKILL_LIMIT_EXCEEDED) from exc
            if str(exc) == "selected_skill_invalid":
                raise SessionServiceError(SessionErrorCode.SELECTED_SKILL_INVALID) from exc
            raise
        except Exception as exc:
            if str(exc) == "attachment_unsupported":
                raise SessionServiceError(SessionErrorCode.ATTACHMENT_UNSUPPORTED) from exc
            if str(exc).startswith(("preparation_", "attachment_resolver_", "attachment_not_found")):
                raise SessionServiceError(SessionErrorCode.ATTACHMENT_PREPARATION_FAILED) from exc
            raise SessionServiceError(SessionErrorCode.RUN_FAILED) from exc
        if outcome.state.response is None:
            raise SessionServiceError(SessionErrorCode.RUN_FAILED)
        return SessionTurnResult(
            session_id=session_id, revision=updated.revision, run_id=run.run_id,
            session_status=SessionStatus.OPEN, response=outcome.state.response, run=run,
        )

    async def compact_session(
        self, *, session_id: str, actor_id: str, expected_revision: int
    ) -> SessionCompactionResult:
        self._require_accepting()
        record, spec = await self._execution_record(
            session_id=session_id,
            actor_id=actor_id,
            expected_revision=expected_revision,
        )
        if record.phase is SessionPhase.AWAITING_INTERACTION:
            raise SessionServiceError(SessionErrorCode.APPROVAL_REQUIRED)
        compacted, updated, run = await self._runs.compact(
            record, actor_id=actor_id, spec=spec
        )
        return SessionCompactionResult(
            session_id=session_id,
            revision=updated.revision,
            run_id=run.run_id,
            compacted=compacted,
            run=run,
        )

    async def set_mode(
        self, *, session_id: str, mode: SessionMode, actor_id: str, expected_revision: int
    ) -> SessionMetadata:
        record = await self._require(session_id, actor_id, expected_revision)
        await self._require_active_project_for_session(record, actor_id)
        updated = replace(
            record, mode=mode, config_revision=record.config_revision + 1,
            revision=record.revision + 1,
            updated_at=datetime.now(timezone.utc),
        )
        if not await self._store.compare_and_set_session(updated, expected_revision=record.revision):
            raise SessionServiceError(SessionErrorCode.STALE_REVISION)
        return self._metadata(updated)

    async def set_plugin_enabled(
        self, *, session_id: str, plugin_id: str, enabled: bool, actor_id: str,
        expected_revision: int,
    ) -> SessionMetadata:
        """Persist a Session-local restriction without changing plugin contracts."""

        if not plugin_id or len(plugin_id) > 64:
            raise ValueError("plugin_id is invalid")
        record = await self._require(session_id, actor_id, expected_revision)
        await self._require_active_project_for_session(record, actor_id)
        disabled = set(record.disabled_plugin_ids)
        if enabled:
            disabled.discard(plugin_id)
        else:
            disabled.add(plugin_id)
        next_disabled = tuple(sorted(disabled))
        if next_disabled == record.disabled_plugin_ids:
            return self._metadata(record)
        updated = replace(
            record,
            disabled_plugin_ids=next_disabled,
            config_revision=record.config_revision + 1,
            revision=record.revision + 1,
            updated_at=datetime.now(timezone.utc),
        )
        if not await self._store.compare_and_set_session(
            updated, expected_revision=record.revision
        ):
            raise SessionServiceError(SessionErrorCode.STALE_REVISION)
        return self._metadata(updated)

    async def set_model(
        self, *, session_id: str, model_id: str, actor_id: str, expected_revision: int
    ) -> SessionMetadata:
        """Select the registered model used by the next Run of an idle Session.

        An expired Session is dormant history, not a deleted conversation.  Model
        selection is an explicit intent to continue it, so reactivate it in the
        same optimistic update that records the selection.
        """

        record = await self._require_history(session_id, actor_id)
        if record.status is SessionStatus.HISTORICAL:
            raise SessionServiceError(SessionErrorCode.HISTORICAL)
        await self._require_active_project_for_session(record, actor_id)
        if record.revision != expected_revision:
            raise SessionServiceError(SessionErrorCode.STALE_REVISION)
        if record.status is SessionStatus.RUNNING or record.phase is SessionPhase.AWAITING_INTERACTION:
            raise SessionServiceError(SessionErrorCode.BUSY)
        if not self._is_model_available(model_id):
            raise SessionServiceError(SessionErrorCode.MODEL_UNAVAILABLE)
        reactivate = record.status is SessionStatus.EXPIRED
        if record.model_id == model_id and not reactivate:
            return self._metadata(record)
        now = datetime.now(timezone.utc)
        updated = replace(
            record,
            model_id=model_id,
            config_revision=(
                record.config_revision + 1
                if record.model_id != model_id else record.config_revision
            ),
            status=SessionStatus.OPEN if reactivate else record.status,
            revision=record.revision + 1,
            updated_at=now,
            expires_at=now + self._idle_ttl if reactivate else record.expires_at,
        )
        if not await self._store.compare_and_set_session(
            updated, expected_revision=record.revision
        ):
            raise SessionServiceError(SessionErrorCode.STALE_REVISION)
        return self._metadata(updated)

    async def reply_interaction(
        self, *, session_id: str, interaction_id: str,
        interaction_revision: int, response: dict[str, object],
        prepared_action_hash: str | None, actor_id: str,
        expected_revision: int,
    ) -> SessionTurnResult:
        existing_interaction = await self._store.get_interaction(interaction_id)
        if (
            existing_interaction is not None
            and existing_interaction.status is InteractionStatus.CANCELLED
            and existing_interaction.session_id == session_id
            and existing_interaction.requested_actor_id == actor_id
        ):
            raise SessionServiceError(SessionErrorCode.INTERACTION_CANCELLED)
        record, spec = await self._execution_record(
            session_id=session_id,
            actor_id=actor_id,
            expected_revision=expected_revision,
        )
        if record.phase is not SessionPhase.AWAITING_INTERACTION:
            raise SessionServiceError(SessionErrorCode.APPROVAL_REQUIRED)
        try:
            decided = await self._interactions.reply(
                interaction_id, response,
                expected_record_revision=interaction_revision,
                actor_id=actor_id, session_id=session_id,
                prepared_action_hash=prepared_action_hash,
                now=datetime.now(timezone.utc),
            )
        except InteractionConflict as exc:
            if str(exc) == "interaction_cancelled":
                raise SessionServiceError(SessionErrorCode.INTERACTION_CANCELLED) from exc
            # A crash can occur after the approval CAS but before the continuation
            # Run is claimed. Replaying the same approval resumes that exact call;
            # ToolCall/authorization CAS still prevents a second Adapter dispatch.
            if (
                str(exc) != "interaction_already_decided"
                or response.get("decision") not in {"approve_once", "approve_for_session"}
            ):
                raise SessionServiceError(SessionErrorCode.APPROVAL_MISMATCH) from exc
            decided = await self._store.get_interaction(interaction_id)
            if (
                decided is None
                or decided.status is not InteractionStatus.APPROVED
                or decided.session_id != session_id
                or decided.requested_actor_id != actor_id
                or decided.decided_by != actor_id
                or decided.prepared_action_hash != prepared_action_hash
                or decided.response != response
            ):
                raise SessionServiceError(SessionErrorCode.APPROVAL_MISMATCH) from exc
            calls = await self._store.list_tool_calls(session_id)
            if not any(
                call.interaction_id == interaction_id
                and (
                    call.status is ToolCallStatus.AWAITING_INTERACTION
                    or (
                        call.status is ToolCallStatus.RUNNING
                        and call.dispatch_phase is DispatchPhase.CLAIMED
                    )
                )
                for call in calls
            ):
                raise SessionServiceError(SessionErrorCode.APPROVAL_MISMATCH) from exc
        try:
            outcome, updated, run = await self._runs.execute(
                record, actor_id=actor_id, spec=spec,
                query=str(response), interaction=decided,
            )
        except ValueError as exc:
            if "PreparedAction" in str(exc):
                raise SessionServiceError(
                    SessionErrorCode.APPROVAL_ACTION_INVALIDATED
                ) from exc
            raise SessionServiceError(SessionErrorCode.RUN_FAILED) from exc
        except Exception as exc:
            raise SessionServiceError(SessionErrorCode.RUN_FAILED) from exc
        if outcome.state.response is None:
            raise SessionServiceError(SessionErrorCode.RUN_FAILED)
        return SessionTurnResult(
            session_id=session_id, revision=updated.revision, run_id=run.run_id,
            session_status=SessionStatus.OPEN, response=outcome.state.response, run=run,
        )

    async def list_machines(self) -> tuple[dict[str, object], ...]:
        if self._managed_hosts is not None:
            return tuple(item.model_dump(mode="json") for item in await self._managed_hosts.list_hosts())
        assert self._inventory is not None
        return self._inventory.safe_machine_summaries()

    async def set_server_scope(
        self,
        *,
        session_id: str,
        machine_ids: tuple[str, ...],
        actor_id: str,
        expected_revision: int,
    ) -> SessionMetadata:
        record = await self._require(session_id, actor_id, expected_revision)
        await self._require_active_project_for_session(record, actor_id)
        normalized = tuple(sorted(set(machine_ids)))
        if self._managed_hosts is not None:
            previous_scope = await self._managed_hosts.session_scope(session_id)
            removed_machine_ids = tuple(
                machine_id for machine_id in previous_scope.machine_ids
                if machine_id not in normalized
            )
            if removed_machine_ids:
                await self._cancel_runs_for_scope_change(record)
                record = await self._require(session_id, actor_id, None)
                await self._require_active_project_for_session(record, actor_id)
            try:
                scope = await self._managed_hosts.update_session_scope(
                    session_id, record.project_id,
                    SessionServerScopeUpdateRequest(
                        expected_revision=record.scope_revision, enabled_machine_ids=normalized,
                    ),
                )
            except ManagedHostServiceError as exc:
                code = (
                    SessionErrorCode.STALE_REVISION
                    if exc.code is Phase10ApiErrorCode.STALE_REVISION
                    else SessionErrorCode.SERVER_SCOPE_DENIED
                )
                raise SessionServiceError(code) from exc
            config_revision = scope.revision
            normalized = scope.machine_ids
            if removed_machine_ids:
                await self._store.revoke_reusable_grants(
                    session_id, revoked_at=datetime.now(timezone.utc)
                )
                await self._disconnect_removed_servers(removed_machine_ids)
        else:
            assert self._inventory is not None
            machines = tuple(self._inventory.host(item) for item in normalized)
            config_revision = max(
                (machine.config_revision for machine in machines), default=1
            )
        updated = replace(
            record,
            machine_scope=(record.machine_scope if self._managed_hosts is not None else normalized),
            scope_revision=(
                scope.revision
                if self._managed_hosts is not None else record.scope_revision + 1
            ),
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

    async def reconcile_project_scope(
        self,
        *,
        project_id: str,
        allowed_machine_ids: tuple[str, ...],
        project_scope_revision: int,
    ) -> None:
        """Apply a Project range contraction to every active Session."""

        if self._managed_hosts is None:
            return
        disconnected: set[str] = set()
        for record in await self._store.list_sessions():
            if (
                record.project_id != project_id
                or record.status in {SessionStatus.CLOSED, SessionStatus.HISTORICAL}
            ):
                continue
            scope = await self._managed_hosts.session_scope(record.session_id)
            removed_machine_ids = tuple(
                machine_id for machine_id in scope.machine_ids
                if machine_id not in allowed_machine_ids
            )
            if not removed_machine_ids:
                continue
            await self._cancel_runs_for_scope_change(record)
            current = await self._store.get_session(record.session_id)
            if current is None:
                continue
            try:
                restricted = await self._managed_hosts.restrict_session_scope(
                    record.session_id,
                    allowed_machine_ids=allowed_machine_ids,
                    source_project_scope_revision=project_scope_revision,
                )
            except ManagedHostServiceError as exc:
                if exc.code is Phase10ApiErrorCode.STALE_REVISION:
                    raise SessionServiceError(SessionErrorCode.STALE_REVISION) from exc
                raise
            await self._store.revoke_reusable_grants(
                record.session_id, revoked_at=datetime.now(timezone.utc)
            )
            updated = replace(
                current,
                scope_revision=restricted.revision,
                config_revision=restricted.revision,
                phase=SessionPhase.DISCUSSION,
                revision=current.revision + 1,
                updated_at=datetime.now(timezone.utc),
            )
            if not await self._store.compare_and_set_session(
                updated, expected_revision=current.revision
            ):
                raise SessionServiceError(SessionErrorCode.STALE_REVISION)
            disconnected.update(removed_machine_ids)
        await self._disconnect_removed_servers(tuple(sorted(disconnected)))

    async def _cancel_runs_for_scope_change(self, record: SessionRecord) -> None:
        active = self._active_runs.get(record.session_id)
        if active is not None:
            await self._store.cancel_run_with_interaction_cleanup(
                record.session_id, active.run_id, record.actor_id, "server_scope_changed"
            )
            active.cancellation.cancel()
            if active.task is not asyncio.current_task():
                await asyncio.gather(active.task, return_exceptions=True)
            return
        for run in await self._store.list_runs(record.session_id):
            if run.status in {RunStatus.PENDING, RunStatus.RUNNING}:
                await self._store.cancel_run_with_interaction_cleanup(
                    record.session_id, run.run_id, record.actor_id, "server_scope_changed"
                )

    async def _disconnect_removed_servers(self, machine_ids: tuple[str, ...]) -> None:
        if self._scope_disconnector is None:
            return
        for machine_id in machine_ids:
            await self._scope_disconnector(machine_id)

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
        return await self._resume_record(record)

    async def read_session_history(
        self, *, session_id: str, actor_id: str
    ) -> SessionResumeResult:
        """Read an active or expired Session without reviving its authority."""

        record = await self._require_history(session_id, actor_id)
        return await self._resume_record(record)

    async def _resume_record(self, record: SessionRecord) -> SessionResumeResult:
        session_id = record.session_id
        runs = await self._store.list_runs(session_id)
        messages = await self._store.list_messages(session_id)
        message_attachments = await self._store.list_message_attachments(session_id)
        tool_calls = await self._store.list_tool_calls(session_id)
        interactions = await self._store.list_interactions(session_id)
        verification_facts = await self._store.list_verification_facts(session_id)
        artifacts = await self._store.list_artifacts(session_id)
        interaction = (
            await self._store.get_pending_interaction(session_id)
            if record.phase is SessionPhase.AWAITING_INTERACTION else None
        )
        replay = await self._session_replay(
            messages, tool_calls, interactions, verification_facts, artifacts, runs,
            message_attachments,
        )
        return SessionResumeResult(
            metadata=self._metadata(
                record, run_ids=tuple(item.run_id for item in runs)
            ),
            replay=replay,
            interaction_request=interaction,
        )

    async def _session_replay(
        self, messages, tool_calls, interactions, verification_facts, artifacts, runs,
        message_attachments,
    ) -> tuple[SessionReplayEntry, ...]:
        projected: list[tuple[datetime, int, dict[str, object]]] = []
        for message in messages:
            if message.role.value not in {"user", "assistant"}:
                continue
            reasoning = message.protocol.get("reasoning_content")
            if message.kind.value != "text" and not (
                message.role.value == "assistant" and isinstance(reasoning, str) and reasoning
            ):
                continue
            if not message.content and not reasoning:
                continue
            projected.append((
                message.created_at,
                message.sequence,
                {
                    "entry_id": message.message_id,
                    "run_id": message.run_id,
                    "kind": message.role.value,
                    "content": message.content,
                    "attachments": message_attachments.get(message.message_id, ()),
                    "reasoning": reasoning if isinstance(reasoning, str) else None,
                    "created_at": message.created_at,
                },
            ))
        terminal = {
            "succeeded", "partial", "failed", "denied", "cancelled",
            "interrupted", "unknown",
        }
        ledger = ChangeLedger()
        for call in tool_calls:
            source = call.result if call.result is not None else call.error
            if source is not None:
                ledger = append_tool_result(
                    ledger,
                    call_id=call.source_call_id,
                    tool_name=call.tool_name,
                    status=call.status.value,
                    summary=str(source.get("summary") or call.status.value),
                    data=source,
                )
        changes_by_call: dict[str, list[dict[str, object]]] = {}
        for item in ledger.changes:
            changes_by_call.setdefault(item.call_id, []).append(item.model_dump(mode="json"))
        facts_by_call: dict[str, list[dict[str, object]]] = {}
        for item in verification_facts:
            facts_by_call.setdefault(item.source_call_id, []).append({
                "disposition": item.disposition.value,
                "summary": item.safe_summary,
                "evidence_refs": list(item.evidence_refs),
            })
        artifacts_by_call: dict[str, list[dict[str, object]]] = {}
        for item in artifacts:
            if item.tool_call_part_id is None:
                continue
            artifacts_by_call.setdefault(item.tool_call_part_id, []).append({
                "artifact_id": item.artifact_id,
                "name": (
                    f"Locked {item.artifact_id[:10]}.{_artifact_extension(item.media_type)}"
                    if item.redaction_class.value == "sensitive"
                    else f"{item.artifact_id[:10]}.{_artifact_extension(item.media_type)}"
                ),
                "media_type": item.media_type,
                "byte_count": item.byte_count,
                "line_count": item.line_count,
                "redaction_class": item.redaction_class.value,
                "url": (
                    f"/api/artifacts/{item.artifact_id}"
                    if item.redaction_class.value != "sensitive" else None
                ),
            })
        for call in tool_calls:
            if call.status.value not in terminal:
                continue
            summary: dict[str, object] = {
                "effect_kind": call.effect_kind,
                "arguments": _redact_json(dict(call.arguments), self._redactor),
                "artifact_ids": list(call.artifact_ids),
                "changes": changes_by_call.get(call.source_call_id, []),
                "verifications": facts_by_call.get(call.source_call_id, []),
                "artifacts": artifacts_by_call.get(call.part_id, []),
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
                presentation = source.get("presentation")
                if isinstance(presentation, dict):
                    title = presentation.get("title")
                    detail = presentation.get("summary")
                    facts = presentation.get("facts")
                    if isinstance(title, str) and isinstance(detail, str):
                        summary["presentation"] = {
                            "title": title[:160],
                            "summary": detail[:1024],
                            "facts": facts[:16] if isinstance(facts, list) else [],
                        }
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
        for interaction in interactions:
            action = (
                await self._store.get_prepared_action(interaction.prepared_action_id)
                if interaction.prepared_action_id else None
            )
            response = _redact_json(interaction.response, self._redactor)
            interaction_payload: dict[str, object] = {
                "interaction_id": interaction.interaction_id,
                "kind": interaction.kind.value,
                "status": interaction.status.value,
                "record_revision": interaction.record_revision,
                "response_schema": dict(interaction.response_schema),
                "prepared_action_hash": interaction.prepared_action_hash,
                "safe_payload": _redact_json(interaction.safe_payload, self._redactor),
                "response": response,
                "created_at": interaction.created_at.isoformat(),
                "decided_at": interaction.decided_at.isoformat() if interaction.decided_at else None,
                "expires_at": interaction.expires_at.isoformat() if interaction.expires_at else None,
            }
            if action is not None:
                interaction_payload["prepared_action"] = _prepared_action_view(action)
            projected.append((
                interaction.created_at,
                750_000,
                {
                    "entry_id": interaction.interaction_id,
                    "run_id": interaction.source_run_id,
                    "kind": "interaction",
                    "interaction": interaction_payload,
                    "created_at": interaction.created_at,
                },
            ))
        for run in runs:
            if run.status.value in {"pending", "running"}:
                continue
            occurred_at = run.completed_at or run.started_at
            duration_ms = (
                max(0, int((run.completed_at - run.started_at).total_seconds() * 1000))
                if run.completed_at else None
            )
            projected.append((
                occurred_at,
                2_000_000,
                {
                    "entry_id": f"run-status-{run.run_id}",
                    "run_id": run.run_id,
                    "kind": "run_status",
                    "run_status": run.status.value,
                    "duration_ms": duration_ms,
                    "created_at": occurred_at,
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

    async def inspect_session(self, *, session_id: str, actor_id: str):
        """Return authoritative read-only facts used by delivery-layer detail views."""

        await self._require_history(session_id, actor_id)
        return (
            await self.read_session_history(session_id=session_id, actor_id=actor_id),
            await self._store.get_storage_usage(session_id),
            await self._store.list_runs(session_id),
            await self._store.list_interactions(session_id),
        )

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
        await self._require_active_project_for_session(record, actor_id)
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
        record = await self._require_history(session_id, actor_id)
        await self._require_active_project_for_session(record, actor_id)
        if record.revision != expected_revision:
            raise SessionServiceError(SessionErrorCode.STALE_REVISION)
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
            try:
                await self._require_active_project_for_session(record, record.actor_id)
            except SessionServiceError as exc:
                if exc.code in {
                    SessionErrorCode.PROJECT_ARCHIVED,
                    SessionErrorCode.PROJECT_NOT_FOUND,
                }:
                    continue
                raise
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
        if record.status is SessionStatus.HISTORICAL:
            raise SessionServiceError(SessionErrorCode.HISTORICAL)
        if record.status in {SessionStatus.CLOSED, SessionStatus.EXPIRED}:
            raise SessionServiceError(SessionErrorCode.CLOSED)
        return record

    async def _require_history(
        self, session_id: str, actor_id: str
    ) -> SessionRecord:
        record = await self._store.get_session(session_id)
        if record is None or record.status is SessionStatus.CLOSED:
            raise SessionServiceError(SessionErrorCode.NOT_FOUND)
        if record.actor_id != actor_id:
            raise SessionServiceError(SessionErrorCode.ACTOR_MISMATCH)
        return record

    async def _resolve_execution_spec(
        self, record: SessionRecord, *, actor_id: str
    ) -> RunSpec:
        """Resolve current runtime facts; Session snapshots remain audit metadata."""

        spec = self._run_spec_factory(record.environment_id)
        if not self._is_model_available(record.model_id):
            raise SessionServiceError(SessionErrorCode.MODEL_UNAVAILABLE)
        project = await self._require_active_project_for_session(record, actor_id)
        remote_scope: ServerScopeSnapshot | None = None
        if self._managed_hosts is not None:
            remote_scope = await self._managed_hosts.session_scope(record.session_id)
            if remote_scope.revision != record.scope_revision:
                raise SessionServiceError(SessionErrorCode.STALE_REVISION)
        remote_tools_visible = remote_scope is not None and bool(remote_scope.machine_ids)
        tool_snapshot = tuple(
            item for item in spec.tool_snapshot
            if item.name != "remote_execute" or remote_tools_visible
        )
        return replace(
            spec, model_id=record.model_id, tool_snapshot=tool_snapshot,
            project_snapshot={
                "project_id": project.project_id,
                "workspace_root": project.workspace_root,
                "project_revision": project.revision,
            },
            server_scope_snapshot=(
                remote_scope.model_dump(mode="json") if remote_scope is not None else None
            ),
        )

    def _is_model_available(self, model_id: str) -> bool:
        if self._model_available is not None:
            return self._model_available(model_id)
        return not self._model_ids or model_id in self._model_ids

    async def _execution_record(
        self,
        *,
        session_id: str,
        actor_id: str,
        expected_revision: int,
    ) -> tuple[SessionRecord, RunSpec]:
        record = await self._store.get_session(session_id)
        if record is None:
            raise SessionServiceError(SessionErrorCode.NOT_FOUND)
        if record.actor_id != actor_id:
            raise SessionServiceError(SessionErrorCode.ACTOR_MISMATCH)
        if record.revision != expected_revision:
            raise SessionServiceError(SessionErrorCode.STALE_REVISION)
        if record.status is SessionStatus.HISTORICAL:
            raise SessionServiceError(SessionErrorCode.HISTORICAL)
        if record.status is SessionStatus.CLOSED:
            raise SessionServiceError(SessionErrorCode.CLOSED)
        # This is deliberately before the reopen CAS: a removed model must not
        # claim a Run or append a user message merely by opening history.
        spec = await self._resolve_execution_spec(record, actor_id=actor_id)
        if record.status is SessionStatus.EXPIRED:
            now = datetime.now(timezone.utc)
            reopened = await self._store.reopen_expired_session(
                session_id,
                actor_id=actor_id,
                expected_revision=expected_revision,
                now=now,
                expires_at=now + self._idle_ttl,
            )
            if reopened is None:
                raise SessionServiceError(SessionErrorCode.STALE_REVISION)
            record = reopened
        if record.status is not SessionStatus.OPEN:
            raise SessionServiceError(SessionErrorCode.BUSY)
        return record, spec

    async def _require_active_project_for_session(
        self, record: SessionRecord, actor_id: str
    ) -> ProjectRecord:
        """Return the owned active Project that authorizes Session mutation."""

        project = await self._store.get_project(record.project_id)
        if project is None or project.actor_id != actor_id:
            raise SessionServiceError(SessionErrorCode.PROJECT_NOT_FOUND)
        if project.workspace_root != record.workspace_root:
            raise SessionServiceError(SessionErrorCode.PROJECT_NOT_FOUND)
        if project.status is not ProjectStatus.ACTIVE:
            raise SessionServiceError(SessionErrorCode.PROJECT_ARCHIVED)
        return project

    @staticmethod
    def _metadata(
        record: SessionRecord, *, run_ids: tuple[str, ...] = ()
    ) -> SessionMetadata:
        return SessionMetadata(
            session_id=record.session_id, actor_id=record.actor_id,
            project_id=record.project_id,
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
            scope_revision=record.scope_revision,
            disabled_plugin_ids=record.disabled_plugin_ids,
        )

    def _require_accepting(self) -> None:
        if not self._accepting:
            raise SessionServiceError(SessionErrorCode.UNAVAILABLE)


def _prepared_action_view(action) -> dict[str, object]:
    return {
        "action_id": action.action_id,
        "action_hash": action.action_hash,
        "tool_name": action.tool_name,
        "risk": action.risk,
        "targets": list(action.resolved_targets),
        "workspace_root": action.workspace_root,
        "created_at": action.created_at.isoformat(),
        "expires_at": action.expires_at.isoformat(),
        "preview": action.preview.model_dump(mode="json"),
        "effect": action.effect.model_dump(mode="json"),
        "verification": {
            "required": action.verification_contract.required,
            "owner": action.verification_contract.owner,
            "method": action.verification_contract.method,
            "target_refs": list(action.verification_contract.target_refs),
            "success_criteria": dict(action.verification_contract.success_criteria),
        },
    }


def _redact_json(value, redactor: Redactor | None):
    if isinstance(value, str):
        return redactor.redact(value) if redactor is not None else value
    if isinstance(value, Mapping):
        return {str(key): _redact_json(child, redactor) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_json(child, redactor) for child in value]
    return value


def _artifact_extension(media_type: str) -> str:
    return {
        "text/plain": "txt",
        "application/json": "json",
        "image/png": "png",
        "image/jpeg": "jpg",
        "image/webp": "webp",
    }.get(media_type, "bin")
