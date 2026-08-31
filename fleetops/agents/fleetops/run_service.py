"""Persistent Run claim, Agent invocation, and fact projection."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from datetime import datetime, timezone
from uuid import uuid4

from fleetops.agent_runtime.run_context import RunContext, RunSpec
from fleetops.agent_runtime.events import RuntimeEventType
from fleetops.agent_runtime.outcome import RunOutcome, RunStatus as AgentRunStatus
from fleetops.agents.fleetops.agent import FleetOpsAgent
from fleetops.agents.fleetops.active_runs import ActiveRunRegistry
from fleetops.agents.fleetops.session_store import (
    MessageKind, MessageRecord, MessageRole, RunRecord, RunStatus,
    SessionPhase, SessionRecord, SessionStatus, SessionStore,
)
from fleetops.agents.fleetops.tool_calls import (
    DispatchPhase,
    TERMINAL_TOOL_CALL_STATUSES,
    ToolCallStatus,
)
from fleetops.agents.fleetops.state import FleetOpsAgentState
from fleetops.agents.fleetops.session_schemas import RunPresentation
from fleetops.llm.types import LLMMediaPart, LLMMessage, LLMRole, LLMTextPart
from fleetops.application.services.interaction_service import InteractionRequest
from fleetops.infrastructure.attachments.resolver import (
    AttachmentResolver,
    PreparedAttachment,
    wrap_untrusted_text,
)
from fleetops.application.ports.project import project_access_context
from fleetops.domain.project import ProjectAccessContext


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
        context_factory: Callable[[str, RunSpec, str, int, str, ProjectAccessContext], RunContext],
        active_runs: ActiveRunRegistry,
        attachment_resolver: AttachmentResolver | None = None,
        run_model_snapshot: Callable[[str, str], Awaitable[None]] | None = None,
    ) -> None:
        self._agent = agent
        self._store = store
        self._context_factory = context_factory
        self._active_runs = active_runs
        self._attachment_resolver = attachment_resolver
        self._run_model_snapshot = run_model_snapshot

    async def execute(
        self,
        session: SessionRecord,
        *,
        actor_id: str,
        spec: RunSpec,
        query: str,
        interaction: InteractionRequest | None = None,
        selected_skill_ids: tuple[str, ...] = (),
        attachment_ids: tuple[str, ...] = (),
    ) -> tuple[RunOutcome[FleetOpsAgentState], SessionRecord, RunPresentation]:
        now = datetime.now(timezone.utc)
        run_id = f"r-{uuid4().hex}"
        run = _new_run_record(
            run_id=run_id,
            session=session,
            trigger="user_message",
            spec=spec,
            started_at=now,
        )
        existing = await self._store.list_messages(session.session_id)
        # Construct the context before claiming persistent state. Runtime/spec
        # incompatibilities are deterministic and must not leave a running Run.
        context = self._context_factory(
            actor_id, spec, session.session_id, session.revision + 1, run_id,
            await self._project_access(session, actor_id),
        )
        context.disabled_plugin_ids = session.disabled_plugin_ids
        trigger = (
            MessageRecord(
                message_id=f"m-{uuid4().hex}", session_id=session.session_id,
                run_id=run_id, sequence=len(existing) + 1, role=MessageRole.USER,
                kind=MessageKind.TEXT, content=query,
                protocol={
                    "selected_skill_ids": list(selected_skill_ids),
                    "attachment_ids": list(attachment_ids),
                },
                coverage_start_message_id=None, coverage_end_message_id=None,
                tail_start_message_id=None, created_at=now,
            )
            if interaction is None else None
        )
        if not await self._store.claim_run_with_skill_snapshot(
            run,
            expected_session_revision=session.revision,
            user_message=trigger,
            project_id=session.project_id,
            selected_skill_ids=selected_skill_ids,
            attachment_ids=attachment_ids,
            actor_id=actor_id,
        ):
            raise RuntimeError("Session already has an active Run or its revision is stale")
        claimed = await self._store.get_session(session.session_id)
        memory_source_ids = (
            (f"session-message:{trigger.message_id}",)
            if (
                trigger is not None
                and "propose_memory" in spec.tool_names
                and not query.startswith("/no-memory")
            )
            else ()
        )
        try:
            if self._run_model_snapshot is not None:
                await self._run_model_snapshot(run_id, spec.model_id)
            if claimed is None:
                raise RuntimeError("Claimed Session could not be reloaded")
            self._active_runs.register(
                session.session_id, run_id, actor_id, context.cancellation
            )
            prepared_by_id: Mapping[str, PreparedAttachment] = {}
            if attachment_ids:
                capabilities = self._agent.runtime.llm_for(spec.model_id).capabilities
                if self._attachment_resolver is not None:
                    prepared_by_id = {
                        item.attachment_id: item
                        for item in await self._prepare_attachments(
                            run_id, attachment_ids, capabilities, context=context
                        )
                    }
                else:
                    for attachment_id in attachment_ids:
                        await self._store.update_run_attachment_snapshot(
                            run_id, attachment_id, resolver_plan="reject",
                            visibility="rejected", provider_transport=None,
                            prepared_sha256=None, derivative_id=None,
                            result_code="attachment_resolver_unconfigured",
                            prepared_at=datetime.now(timezone.utc),
                            model_capability_snapshot={"attachments": capabilities.attachments},
                        )
                    raise RuntimeError("attachment_resolver_unconfigured")
            attachment_projection = await self._store.list_message_attachments(session.session_id)
            current_messages = await self._store.list_messages(session.session_id)
            history = _llm_messages(
                current_messages if not existing and interaction is None else existing,
                attachment_projection,
                prepared_by_id,
            )
            if interaction is not None:
                state = FleetOpsAgentState(
                    query=query, environment_id=session.environment_id,
                    messages=history, memory_source_ids=memory_source_ids,
                    workspace_root=session.workspace_root,
                )
                outcome = await self._agent.resume_interaction(state, interaction, context)
            elif not existing and history:
                # The trigger message was claimed just above.  Invoke the loop
                # with its media parts directly; ``continue_turn`` would append
                # the same user text a second time.
                state = FleetOpsAgentState(
                    query=query, environment_id=session.environment_id,
                    messages=history, memory_source_ids=memory_source_ids,
                    workspace_root=session.workspace_root,
                )
                outcome = await self._agent._run_state(state, context)
            elif history:
                state = FleetOpsAgentState(
                    query=query, environment_id=session.environment_id,
                    messages=history, memory_source_ids=memory_source_ids,
                    workspace_root=session.workspace_root,
                )
                outcome = await self._agent.continue_turn(state, query, context)
            else:
                from fleetops.agents.fleetops.schemas import FleetOpsRequest
                outcome = await self._agent.run(
                    FleetOpsRequest(query=query, environment_id=session.environment_id),
                    context,
                )
            await self._finalize_run_tool_calls(
                session.session_id,
                run_id,
                preserve_interaction=outcome.state.awaiting_interaction is not None,
            )
            agent_completed = outcome.status is AgentRunStatus.COMPLETED
            finished = replace(
                run, status=(RunStatus.COMPLETED if agent_completed else RunStatus.FAILED),
                completed_at=datetime.now(timezone.utc),
                cancel_reason=(None if agent_completed else outcome.error_code),
                llm_calls=outcome.budget.llm_calls,
                tool_calls=outcome.budget.tool_calls,
                input_tokens=context.usage.input_tokens,
                output_tokens=context.usage.output_tokens,
                cached_tokens=context.usage.cached_tokens,
                usage_reported=context.usage.usage_reported,
                llm_latency_ms=context.usage.llm_latency_ms,
                tool_latency_ms=context.usage.tool_latency_ms,
            )
            if not await self._store.finish_run(finished):
                raise RuntimeError("Run terminal state could not be committed")
        except BaseException:
            cancelled = context.cancellation.is_cancelled
            try:
                await self._finalize_run_tool_calls(
                    session.session_id, run_id, preserve_interaction=False
                )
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
            finally:
                self._active_runs.unregister(session.session_id, run_id)
                await self._restore_open_session(session.session_id)
            raise

        self._active_runs.unregister(session.session_id, run_id)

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
        persisted = await self._store.get_run(run_id)
        if persisted is None:
            raise RuntimeError("Committed Run could not be reloaded")
        return outcome, updated, _run_presentation(persisted, outcome)

    async def _prepare_attachments(
        self, run_id: str, attachment_ids: tuple[str, ...], capabilities, *, context: RunContext | None = None
    ) -> tuple[PreparedAttachment, ...]:
        records = []
        for attachment_id in attachment_ids:
            record = await self._attachment_resolver.service._store.get_attachment(attachment_id)
            if record is None:
                raise RuntimeError("attachment_not_found")
            records.append(record)
        plans = await self._attachment_resolver.plan(tuple(records), capabilities)
        prepared = await self._attachment_resolver.prepare(plans)
        for item, value in zip(plans, prepared, strict=True):
            transport = {
                "direct_media": "media_part",
                "provider_file": "provider_file",
                "text_extract": "text_extract",
                "reject": None,
            }[item.kind]
            await self._store.update_run_attachment_snapshot(
                run_id, item.attachment_id,
                resolver_plan=item.kind,
                visibility=value.visibility,
                provider_transport=transport,
                prepared_sha256=value.sha256,
                derivative_id=value.derivative_id,
                result_code=value.failure_code,
                prepared_at=datetime.now(timezone.utc),
                model_capability_snapshot={
                    "attachments": capabilities.attachments,
                    "input": capabilities.input,
                    "provider_file_api": capabilities.provider_file_api,
                    "accepted_mime_types": list(capabilities.accepted_mime_types),
                    "attachment_transports": list(capabilities.attachment_transports),
                },
            )
            if context is not None:
                await context.events.emit(
                    RuntimeEventType.ATTACHMENT_REJECTED
                    if value.failure_code else RuntimeEventType.ATTACHMENT_PREPARED,
                    {
                        "attachment_id": value.attachment_id,
                        "resolver_plan": item.kind,
                        "visibility": value.visibility,
                        "prepared_sha256": value.sha256,
                        "result_code": value.failure_code,
                    },
                )
        if any(item.kind == "reject" or item.failure_code for item in prepared):
            code = next(item.failure_code for item in prepared if item.failure_code) or "attachment_unsupported"
            raise RuntimeError(code)
        return prepared

    async def _project_access(
        self, session: SessionRecord, actor_id: str,
    ) -> ProjectAccessContext:
        project = await self._store.get_project(session.project_id)
        if project is None or project.actor_id != actor_id:
            raise RuntimeError("Session Project is unavailable")
        access = project_access_context(
            project, session_id=session.session_id, environment_id=session.environment_id,
        )
        if access.workspace_root != session.workspace_root:
            raise RuntimeError("Session workspace does not match its Project")
        return access

    async def compact(
        self,
        session: SessionRecord,
        *,
        actor_id: str,
        spec: RunSpec,
    ) -> tuple[bool, SessionRecord, RunPresentation]:
        """Run the existing structured compactor as an explicit Session action."""

        now = datetime.now(timezone.utc)
        run_id = f"r-{uuid4().hex}"
        run = _new_run_record(
            run_id=run_id,
            session=session,
            trigger="manual_compaction",
            spec=spec,
            started_at=now,
        )
        existing = await self._store.list_messages(session.session_id)
        context = self._context_factory(
            actor_id, spec, session.session_id, session.revision + 1, run_id,
            await self._project_access(session, actor_id),
        )
        if not await self._store.claim_run_with_skill_snapshot(
            run,
            expected_session_revision=session.revision,
            user_message=None,
            project_id=session.project_id,
        ):
            raise RuntimeError("Session already has an active Run or its revision is stale")

        try:
            if self._run_model_snapshot is not None:
                await self._run_model_snapshot(run_id, spec.model_id)
            self._active_runs.register(
                session.session_id, run_id, actor_id, context.cancellation
            )
            compacted = await self._agent.compact_history(
                FleetOpsAgentState(
                    query="",
                    environment_id=session.environment_id,
                    messages=_llm_messages(existing),
                    workspace_root=session.workspace_root,
                ),
                context,
            )
            budget = context.budget.snapshot()
            finished = replace(
                run,
                status=RunStatus.COMPLETED,
                completed_at=datetime.now(timezone.utc),
                llm_calls=budget.llm_calls,
                tool_calls=budget.tool_calls,
                input_tokens=context.usage.input_tokens,
                output_tokens=context.usage.output_tokens,
                cached_tokens=context.usage.cached_tokens,
                usage_reported=context.usage.usage_reported,
                llm_latency_ms=context.usage.llm_latency_ms,
                tool_latency_ms=context.usage.tool_latency_ms,
            )
            if not await self._store.finish_run(finished):
                raise RuntimeError("Run terminal state could not be committed")
        except BaseException:
            try:
                await self._store.finish_run(
                    replace(
                        run,
                        status=(
                            RunStatus.CANCELLED
                            if context.cancellation.is_cancelled
                            else RunStatus.INTERRUPTED
                        ),
                        completed_at=datetime.now(timezone.utc),
                        cancel_reason=(
                            "user_requested"
                            if context.cancellation.is_cancelled
                            else None
                        ),
                    )
                )
            finally:
                self._active_runs.unregister(session.session_id, run_id)
                await self._restore_open_session(session.session_id)
            raise

        self._active_runs.unregister(session.session_id, run_id)
        current = await self._store.get_session(session.session_id)
        if current is None:
            raise RuntimeError("Compacted Session could not be reloaded")
        updated = replace(
            current,
            status=SessionStatus.OPEN,
            phase=SessionPhase.DISCUSSION,
            revision=current.revision + 1,
            updated_at=datetime.now(timezone.utc),
        )
        if not await self._store.compare_and_set_session(
            updated, expected_revision=current.revision
        ):
            raise RuntimeError("Session completion CAS failed")
        persisted = await self._store.get_run(run_id)
        if persisted is None:
            raise RuntimeError("Committed Run could not be reloaded")
        return compacted, updated, _completed_run_presentation(persisted)

    async def _finalize_run_tool_calls(
        self, session_id: str, run_id: str, *, preserve_interaction: bool
    ) -> None:
        calls = await self._store.list_tool_calls(session_id)
        for call in calls:
            if call.source_run_id != run_id or call.status in TERMINAL_TOOL_CALL_STATUSES:
                continue
            if (
                preserve_interaction
                and call.status is ToolCallStatus.AWAITING_INTERACTION
            ):
                continue
            unknown_effect = (
                call.status is ToolCallStatus.RUNNING
                and call.dispatch_phase is DispatchPhase.ADAPTER_STARTED
                and call.effect_kind not in {"none", "read"}
            )
            status = (
                ToolCallStatus.UNKNOWN if unknown_effect else ToolCallStatus.INTERRUPTED
            )
            error = {
                "code": (
                    "run_finalized_unknown_effect"
                    if unknown_effect else "run_finalized_before_tool_completion"
                ),
                "category": "internal",
                "safe_message": (
                    "The adapter started but no authoritative receipt was committed."
                    if unknown_effect
                    else "The Run ended before the Tool call reached a terminal state."
                ),
                "repair_owner": "runtime",
                "retry_policy": "never" if unknown_effect else "after_fact_change",
            }
            committed = await self._store.finish_tool_call(
                session_id,
                call.source_call_id,
                status=status,
                result=None,
                error=error,
                artifact_ids=call.artifact_ids,
            )
            if not committed:
                raise RuntimeError("Run ToolCall finalization CAS failed")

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


def _llm_messages(
    records: tuple[MessageRecord, ...],
    attachment_projection: Mapping[str, tuple[Mapping[str, object], ...]] | None = None,
    prepared: Mapping[str, PreparedAttachment] | None = None,
) -> tuple[LLMMessage, ...]:
    compaction = next(
        (item for item in reversed(records) if item.kind is MessageKind.COMPACTION),
        None,
    )
    if compaction is not None and compaction.tail_start_message_id is not None:
        tail_index = next(
            (
                index
                for index, item in enumerate(records)
                if item.message_id == compaction.tail_start_message_id
            ),
            None,
        )
        if tail_index is not None:
            projected = [
                LLMMessage(role=LLMRole.SYSTEM, content=compaction.content or "")
            ]
            projected.extend(
                _message_to_llm(item, attachment_projection, prepared)
                for item in records[tail_index:]
                if item.kind is not MessageKind.COMPACTION
            )
            return tuple(projected)

    return tuple(
        _message_to_llm(item, attachment_projection, prepared)
        for item in records
        if item.kind is not MessageKind.COMPACTION
    )


def _message_to_llm(
    record: MessageRecord,
    attachment_projection: Mapping[str, tuple[Mapping[str, object], ...]] | None = None,
    prepared: Mapping[str, PreparedAttachment] | None = None,
) -> LLMMessage:
    calls = tuple(record.protocol.get("tool_calls", ()))
    attachments = (attachment_projection or {}).get(record.message_id, ())
    parts = []
    for item in attachments:
        attachment_id = str(item["attachment_id"])
        prepared_item = (prepared or {}).get(attachment_id)
        if prepared_item is not None and prepared_item.kind == "text_extract":
            parts.append(LLMTextPart(text=wrap_untrusted_text(prepared_item)))
        else:
            parts.append(LLMMediaPart(
                attachment_id=attachment_id,
                media_type=str(item["media_type"]),
                filename=str(item["name"]),
                source_label=f"attachment:{attachment_id}",
            ))
    parts = tuple(parts)
    return LLMMessage(
        role=LLMRole(record.role.value),
        content=record.content,
        parts=((LLMTextPart(text=record.content), *parts) if record.content and parts else parts),
        tool_calls=calls,
        tool_call_id=record.protocol.get("tool_call_id"),
    )


def _new_run_record(
    *,
    run_id: str,
    session: SessionRecord,
    trigger: str,
    spec: RunSpec,
    started_at: datetime,
) -> RunRecord:
    """Persist the exact capability contract used by either Run entry path."""

    return RunRecord(
        run_id=run_id,
        session_id=session.session_id,
        trigger=trigger,
        status=RunStatus.RUNNING,
        model_id=spec.model_id,
        agent_snapshot={
            "id": spec.agent_id,
            "version": spec.agent_version,
            "project_snapshot": spec.project_snapshot,
        },
        workflow_snapshot={"id": spec.workflow_id, "version": spec.workflow_version},
        prompt_snapshot={
            "version": spec.prompt_version,
            "plugin_instructions": list(spec.plugin_instructions),
            "plugin_audit_assets": [
                {"plugin_id": str(plugin.get("id", "")), **asset}
                for plugin in spec.plugin_snapshot
                if isinstance(plugin, Mapping)
                for asset in plugin.get("audit_assets", ())
                if isinstance(asset, dict)
            ],
        },
        toolset_snapshot={
            "snapshot_schema_version": 1,
            "tools": [item.as_dict() for item in spec.tool_snapshot],
            "plugins": list(spec.plugin_snapshot),
        },
        policy_snapshot={"version": spec.policy_version},
        started_at=started_at,
        completed_at=None,
    )


def _response_phase(response) -> SessionPhase:
    if response is None:
        return SessionPhase.DISCUSSION
    return (
        SessionPhase.AWAITING_INTERACTION
        if response.status.value in {"needs_approval", "needs_user_input"}
        else SessionPhase.DISCUSSION
    )


def _run_presentation(
    run: RunRecord, outcome: RunOutcome[FleetOpsAgentState]
) -> RunPresentation:
    duration_ms = (
        max(0, round((run.completed_at - run.started_at).total_seconds() * 1000))
        if run.started_at is not None and run.completed_at is not None else None
    )
    status = {
        RunStatus.COMPLETED: "completed",
        RunStatus.CANCELLED: "cancelled",
        RunStatus.INTERRUPTED: "interrupted",
        RunStatus.FAILED: "partial" if outcome.state.response and outcome.state.response.completion_outcome == "partial" else "failed",
    }.get(run.status, "failed")
    return RunPresentation(
        run_id=run.run_id, status=status,
        started_at=run.started_at, completed_at=run.completed_at,
        duration_ms=duration_ms, llm_calls=run.llm_calls, tool_calls=run.tool_calls,
        input_tokens=run.input_tokens, output_tokens=run.output_tokens,
        cached_tokens=run.cached_tokens, llm_latency_ms=run.llm_latency_ms,
        tool_latency_ms=run.tool_latency_ms, estimated_cost=run.estimated_cost,
        usage_reported=run.usage_reported,
    )


def _completed_run_presentation(run: RunRecord) -> RunPresentation:
    duration_ms = (
        max(0, round((run.completed_at - run.started_at).total_seconds() * 1000))
        if run.completed_at is not None else None
    )
    return RunPresentation(
        run_id=run.run_id,
        status="completed",
        started_at=run.started_at,
        completed_at=run.completed_at,
        duration_ms=duration_ms,
        llm_calls=run.llm_calls,
        tool_calls=run.tool_calls,
        input_tokens=run.input_tokens,
        output_tokens=run.output_tokens,
        cached_tokens=run.cached_tokens,
        llm_latency_ms=run.llm_latency_ms,
        tool_latency_ms=run.tool_latency_ms,
        estimated_cost=run.estimated_cost,
        usage_reported=run.usage_reported,
    )
