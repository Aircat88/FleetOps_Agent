"""Generic reasoning and Tool invocation nodes for FleetOps."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from uuid import uuid4

from fleetops.agent_runtime.events import RuntimeEventType
from fleetops.agent_runtime.workflow.node import NodeContext
from fleetops.agent_runtime.workflow.types import NodeResult
from fleetops.agents.fleetops.context import FleetOpsContextAssembler
from fleetops.agents.fleetops.message_history import collapse_suspended_call_history
from fleetops.agents.fleetops.convergence import (
    MAX_TOOL_ATTEMPTS,
    READ_ONLY_INVESTIGATION_LIMIT,
    argument_digest,
    enrich_observation,
    is_duplicate_failed_call,
    read_only_investigation_count,
    stalled_error_code,
)
from fleetops.agents.fleetops.prompts import SYSTEM_PROMPT
from fleetops.agents.fleetops.schemas import (
    CapabilityObservation,
    FleetOpsResponse,
    FleetOpsResponseStatus,
)
from fleetops.agents.fleetops.state import FleetOpsAgentState
from fleetops.agents.fleetops.session_store import (
    MessageKind,
    MessageRecord,
    MessageRole,
    SessionStore,
)
from fleetops.agents.fleetops.tool_calls import ToolCallRecord, ToolCallStatus
from fleetops.agents.fleetops.run_termination import project_run_termination
from fleetops.application.services.change_ledger import append_tool_result
from fleetops.llm.types import LLMMessage, LLMRequest, LLMRole, LLMToolCall
from fleetops.tools.core.registry import ToolRegistry
from fleetops.tools.core.runtime import ToolRuntime
from fleetops.tools.core.types import (
    ToolCallIntent,
    ToolConvergenceGroup,
    ToolDirective,
    ToolEffectKind,
    ToolErrorCategory,
    ToolErrorInfo,
    ToolOutcome,
    ToolProgressKind,
    ToolResult,
    ToolStatus,
    ToolValidationIssue,
)


_RECOVERABLE_REPLAN_ERRORS = frozenset({"task_plan_revision_required"})


class DispatchNode:
    async def run(
        self, state: FleetOpsAgentState, context: NodeContext
    ) -> NodeResult[FleetOpsAgentState]:
        del context
        return NodeResult(
            state=state,
            route=("invoke_tool" if state.pending_tool_calls else "reason"),
        )


@dataclass(frozen=True, slots=True)
class ReasonNode:
    tool_registry: ToolRegistry
    tool_names: tuple[str, ...]
    assembler: FleetOpsContextAssembler
    session_store: SessionStore | None = None

    async def run(
        self, state: FleetOpsAgentState, context: NodeContext
    ) -> NodeResult[FleetOpsAgentState]:
        if state.error_code is not None:
            return NodeResult(state=state, route="invalid_response")
        instructions = self.assembler.project_instructions(state.workspace_root)
        fixed_messages = (
            LLMMessage(role=LLMRole.SYSTEM, content=SYSTEM_PROMPT),
            LLMMessage(
                role=LLMRole.SYSTEM,
                content=(
                    "当前受治理运行上下文（可信元数据）："
                    + json.dumps(
                        {
                            "environment_id": state.environment_id,
                            "local_resources": context.run.resource_snapshot,
                        },
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                ),
            ),
            *(
                (LLMMessage(role=LLMRole.SYSTEM, content=instructions),)
                if instructions
                else ()
            ),
        )
        tool_specs = self.tool_registry.get_llm_specs(self.tool_names)
        replan_required = any(
            observation.error is not None
            and observation.error.code in _RECOVERABLE_REPLAN_ERRORS
            for observation in state.capability_observations
        )
        if replan_required:
            fixed_messages += (LLMMessage(
                role=LLMRole.SYSTEM,
                content=(
                    "治理层要求提交或修订 TaskPlan。下一步必须调用 "
                    "fleetops_present_plan，为用户原始变更请求提交完整计划；"
                    "不要解释、重试写操作或向用户再次确认是否需要计划。"
                ),
            ),)
            tool_specs = tuple(
                spec for spec in tool_specs
                if spec.name == "fleetops_present_plan"
            )
            if not tool_specs:
                return _invalid(state, "task_plan_tool_unavailable")
        history = state.messages
        context_window = context.model_capabilities.context_window_tokens
        if self.assembler.needs_compaction(
            history,
            context_window_tokens=context_window,
            max_output_tokens=None,
            fixed_messages=fixed_messages,
            tools=tool_specs,
        ):
            compacted = await self._compact(state, context, context_window)
            if compacted is None:
                await context.run.events.emit(
                    RuntimeEventType.CONTEXT_PACKET_DROPPED,
                    {"reason_code": "context_compaction_failed"},
                )
                return _invalid(state, "context_compaction_failed")
            history = self.assembler.project_compacted_history(
                history,
                summary=compacted.summary,
                context_window_tokens=context_window,
                max_output_tokens=None,
                fixed_messages=fixed_messages,
                tools=tool_specs,
            )
            await context.run.events.emit(
                RuntimeEventType.CONTEXT_PACKET_DROPPED,
                {"reason_code": "llm_history_compaction"},
            )
            if compacted.created:
                await self._persist_compaction(compacted, context)
        request_messages = (*fixed_messages, *history)
        if not self.assembler.fits_request(
            request_messages,
            tool_specs,
            context_window_tokens=context_window,
            max_output_tokens=None,
        ):
            return _invalid(state, "context_window_too_small")
        response = await context.call_llm(
            LLMRequest(
                messages=request_messages,
                tools=tool_specs,
                tool_choice="auto",
                temperature=0.1,
            )
        )
        if replan_required and not response.tool_calls:
            return _invalid(state, "task_plan_tool_required")
        if response.tool_calls:
            call_ids = tuple(call.id for call in response.tool_calls)
            if len(set(call_ids)) != len(call_ids):
                return _invalid(state, "duplicate_tool_call_id")
            assistant = LLMMessage(
                role=LLMRole.ASSISTANT,
                content=response.text,
                tool_calls=response.tool_calls,
            )
            await _persist_assistant_message(
                self.session_store,
                context.run.session_id,
                context.run.run_id,
                assistant,
                self.tool_registry,
            )
            return NodeResult(
                state=state.model_copy(
                    update={
                        "messages": state.messages + (assistant,),
                        "pending_tool_calls": response.tool_calls,
                    }
                ),
                route="tool_calls",
                metadata={"tool_call_count": len(response.tool_calls)},
            )
        if response.text is not None and response.text.strip():
            answer = response.text.strip()
            await _persist_plain_message(
                self.session_store,
                context.run.session_id,
                context.run.run_id,
                MessageRole.ASSISTANT,
                MessageKind.TEXT,
                answer,
            )
            return NodeResult(
                state=state.model_copy(
                    update={
                        "messages": state.messages
                        + (LLMMessage(role=LLMRole.ASSISTANT, content=answer),),
                        "final_answer": answer,
                    }
                ),
                route="final_answer",
            )
        return _invalid(state, "empty_model_response")

    async def _compact(
        self,
        state: FleetOpsAgentState,
        context: NodeContext,
        context_window_tokens: int | None,
    ):
        if self.session_store is None or context.run.session_id is None:
            return None
        records = await self.session_store.list_messages(context.run.session_id)
        facts = await self._protected_facts(state, context, records)

        async def summarize(prompt: str, max_tokens: int) -> str:
            response = await context.call_llm(
                LLMRequest(
                    messages=(LLMMessage(role=LLMRole.USER, content=prompt),),
                    tools=(),
                    tool_choice="none",
                    temperature=0.0,
                    max_output_tokens=max_tokens,
                )
            )
            if response.tool_calls or response.text is None:
                return ""
            return response.text

        try:
            return await self.assembler.compact(
                records,
                context_window_tokens=context_window_tokens,
                max_output_tokens=None,
                protected_facts=facts,
                summarize=summarize,
            )
        except Exception:
            return None

    async def _protected_facts(
        self,
        state: FleetOpsAgentState,
        context: NodeContext,
        records: tuple[MessageRecord, ...],
    ) -> tuple[str, ...]:
        del records
        facts = []
        session_id = context.run.session_id
        if self.session_store is not None and session_id is not None:
            session = await self.session_store.get_session(session_id)
            if session is not None:
                facts.append(
                    "session_scope="
                    + json.dumps(
                        {
                            "mode": session.mode.value,
                            "workspace_root": session.workspace_root,
                            "machine_scope": list(session.machine_scope),
                            "scope_revision": session.scope_revision,
                            "config_revision": session.config_revision,
                        },
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                )
            tool_calls = await self.session_store.list_tool_calls(session_id)
            unresolved = [
                {
                    "call_id": item.source_call_id,
                    "tool_name": item.tool_name,
                    "status": item.status.value,
                    "artifact_ids": list(item.artifact_ids),
                }
                for item in tool_calls
                if item.status in {
                    ToolCallStatus.PENDING,
                    ToolCallStatus.RUNNING,
                    ToolCallStatus.UNKNOWN,
                }
            ]
            if unresolved:
                facts.append(
                    "unresolved_tool_calls="
                    + json.dumps(
                        unresolved,
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                )
            task_plan = await self.session_store.get_task_plan(session_id)
            if task_plan is not None:
                facts.append(
                    "current_task_plan="
                    + task_plan.model_dump_json(
                        exclude={"steps": {"__all__": {"title", "verification"}}}
                    )
                )
        if state.awaiting_plan is not None and not any(
            fact.startswith("current_task_plan=") for fact in facts
        ):
            facts.append(
                "current_task_plan="
                + state.awaiting_plan.model_dump_json(
                    exclude={"steps": {"__all__": {"title", "verification"}}}
                )
            )
        if state.awaiting_approval is not None:
            facts.append(
                "pending_approval="
                + json.dumps(
                    {
                        "plan_id": state.awaiting_approval.plan.plan_id,
                        "plan_hash": state.awaiting_approval.plan.plan_hash,
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                )
            )
        failures = [
            {
                "call_id": item.call_id,
                "tool_name": item.tool_name,
                "error_code": item.error.code if item.error else None,
                "failure_fingerprint": item.failure_fingerprint,
            }
            for item in state.capability_observations
            if item.error is not None or item.failure_fingerprint is not None
        ]
        if failures:
            facts.append(
                "latest_failures="
                + json.dumps(
                    failures,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
            )
        if state.evidence_refs:
            facts.append(
                "artifact_refs="
                + json.dumps(list(state.evidence_refs), separators=(",", ":"))
            )
        return tuple(facts)

    async def _persist_compaction(
        self, result, context: NodeContext
    ) -> None:
        if (
            self.session_store is None
            or context.run.session_id is None
        ):
            return
        records = await self.session_store.list_messages(context.run.session_id)
        await self.session_store.append_message(
            MessageRecord(
                message_id=f"m-{uuid4().hex}",
                session_id=context.run.session_id,
                run_id=context.run.run_id,
                sequence=len(records) + 1,
                role=MessageRole.SYSTEM,
                kind=MessageKind.COMPACTION,
                content=result.summary,
                protocol={"strategy": "llm_structured_summary_v1"},
                coverage_start_message_id=result.coverage_start_message_id,
                coverage_end_message_id=result.coverage_end_message_id,
                tail_start_message_id=result.tail_start_message_id,
                created_at=datetime.now(timezone.utc),
            )
        )


@dataclass(frozen=True, slots=True)
class InvokeToolNode:
    tool_registry: ToolRegistry
    assembler: FleetOpsContextAssembler
    tools: ToolRuntime
    session_store: SessionStore | None = None

    async def run(
        self, state: FleetOpsAgentState, context: NodeContext
    ) -> NodeResult[FleetOpsAgentState]:
        calls = state.pending_tool_calls
        if not calls:
            return NodeResult(state=state, route="observed")
        digests = tuple(argument_digest(call) for call in calls)
        outcomes_by_id: dict[str, ToolOutcome] = {}
        fresh = []
        remaining_read_only = max(
            0,
            READ_ONLY_INVESTIGATION_LIMIT
            - read_only_investigation_count(state.capability_observations),
        )
        for call, digest in zip(calls, digests, strict=True):
            registration = self.tool_registry.resolve(call.name)
            progress_kind = (
                registration.definition.progress_kind
                if registration is not None
                else ToolProgressKind.NONE
            )
            if is_duplicate_failed_call(state.capability_observations, digest):
                outcomes_by_id[call.id] = _duplicate_failure()
                await context.run.events.emit(
                    RuntimeEventType.TOOL_COMPLETED,
                    {
                        "call_id": call.id,
                        "tool_name": call.name,
                        "status": "failed",
                        "error_code": "duplicate_failed_tool_call",
                        "evidence_refs": [],
                        "execution_skipped": True,
                    },
                )
            elif (
                progress_kind is ToolProgressKind.INVESTIGATION
                and remaining_read_only == 0
            ):
                outcomes_by_id[call.id] = _investigation_limit_failure()
                await context.run.events.emit(
                    RuntimeEventType.TOOL_COMPLETED,
                    {
                        "call_id": call.id,
                        "tool_name": call.name,
                        "status": "failed",
                        "error_code": "read_only_investigation_limit_reached",
                        "evidence_refs": [],
                        "execution_skipped": True,
                    },
                )
            else:
                fresh.append(
                    ToolCallIntent(
                        call_id=call.id,
                        tool_name=call.name,
                        arguments_json=call.arguments_json,
                        requested_by_model=True,
                    )
                )
                if progress_kind is ToolProgressKind.INVESTIGATION:
                    remaining_read_only -= 1
        if fresh:
            fresh_outcomes = await self.tools.invoke_many(tuple(fresh), context.run)
            outcomes_by_id.update(
                (intent.call_id, outcome)
                for intent, outcome in zip(fresh, fresh_outcomes, strict=True)
            )
        outcomes = tuple(outcomes_by_id[call.id] for call in calls)
        if len(outcomes) != len(calls):
            return _invalid(state, "tool_outcome_count_mismatch")

        messages = list(state.messages)
        observations = list(state.capability_observations)
        evidence_refs = list(state.evidence_refs)
        change_ledger = state.change_ledger
        awaiting = None
        awaiting_approval = None
        awaiting_plan = None
        resume_plan = None
        terminal_error = None
        for call, outcome, digest in zip(calls, outcomes, digests, strict=True):
            registration = self.tool_registry.resolve(call.name)
            definition = registration.definition if registration is not None else None
            model_context, truncated = self.assembler.project_tool_outcome(outcome)
            result = outcome.result
            messages.append(
                LLMMessage(
                    role=LLMRole.TOOL,
                    tool_call_id=call.id,
                    content=model_context,
                )
            )
            if outcome.directive is not ToolDirective.AWAIT_APPROVAL:
                await _persist_plain_message(
                    self.session_store,
                    context.run.session_id,
                    context.run.run_id,
                    MessageRole.TOOL,
                    MessageKind.TOOL_RESULT,
                    model_context,
                    protocol={"tool_call_id": call.id},
                )
            observation = enrich_observation(
                CapabilityObservation(
                    call_id=call.id,
                    tool_name=call.name,
                    status=result.status,
                    summary=result.summary,
                    model_context=model_context,
                    error=self.assembler.project_tool_error(result.error),
                    evidence_refs=result.artifact_refs,
                    truncated=truncated,
                ),
                call,
                outcome,
                digest,
                effect_kind=(
                    definition.effect_kind if definition else ToolEffectKind.NONE
                ),
                progress_kind=(
                    definition.progress_kind
                    if definition
                    else ToolProgressKind.NONE
                ),
                convergence_group=(
                    definition.convergence_group
                    if definition
                    else ToolConvergenceGroup.DEFAULT
                ),
            )
            observations.append(observation)
            evidence_refs.extend(result.artifact_refs)
            change_ledger = append_tool_result(
                change_ledger,
                call_id=call.id,
                tool_name=call.name,
                status=result.status.value,
                summary=result.summary,
                data=dict(result.data),
            )
            if outcome.directive is ToolDirective.AWAIT_USER_INPUT:
                awaiting = outcome.directive_payload
            elif outcome.directive is ToolDirective.AWAIT_APPROVAL:
                awaiting_approval = outcome.directive_payload
            elif outcome.directive is ToolDirective.AWAIT_PLAN_APPROVAL:
                awaiting_plan = outcome.directive_payload
            elif outcome.directive is ToolDirective.RESUME_TASK_PLAN:
                resume_plan = outcome.directive_payload
            registration = self.tool_registry.resolve(call.name)
            if (
                registration is not None
                and not registration.definition.read_only
                and result.status is ToolStatus.DENIED
                and result.error is not None
                and result.error.category is ToolErrorCategory.PERMISSION
                and result.error.code not in _RECOVERABLE_REPLAN_ERRORS
            ):
                terminal_error = result.error.code

        execution_dispatched = state.approved_plan is not None and any(
            registration is not None and not registration.definition.read_only
            for call in calls
            if (registration := self.tool_registry.resolve(call.name)) is not None
        )
        updated = state.model_copy(
            update={
                "messages": tuple(messages),
                "pending_tool_calls": (),
                "capability_observations": tuple(observations[-MAX_TOOL_ATTEMPTS:]),
                "evidence_refs": tuple(dict.fromkeys(evidence_refs)),
                "change_ledger": change_ledger,
                "awaiting_user_input": awaiting,
                "awaiting_approval": awaiting_approval,
                "awaiting_plan": awaiting_plan,
                "approved_plan": (
                    None if execution_dispatched else state.approved_plan
                ),
            }
        )
        if resume_plan is not None:
            frozen_call = await _resolve_task_plan_call(
                self.session_store,
                self.tool_registry,
                context.run.session_id,
                resume_plan.plan_id,
                resume_plan.revision,
            )
            if frozen_call is None:
                return _invalid(updated, "task_plan_execution_call_unavailable")
            return NodeResult(
                state=updated.model_copy(
                    update={
                        "messages": collapse_suspended_call_history(
                            updated.messages, frozen_call.id
                        ),
                        "pending_tool_calls": (frozen_call,),
                        "capability_observations": tuple(
                            item
                            for item in updated.capability_observations
                            if item.call_id != frozen_call.id
                        ),
                        "approved_plan": resume_plan,
                    }
                ),
                route="resume_task_plan",
            )
        if awaiting is not None:
            await context.run.events.emit(RuntimeEventType.USER_INPUT_REQUESTED)
            return NodeResult(state=updated, route="await_user_input")
        if awaiting_approval is not None:
            return NodeResult(state=updated, route="await_approval")
        if awaiting_plan is not None:
            return NodeResult(state=updated, route="await_plan_approval")
        if terminal_error is not None:
            return NodeResult(
                state=updated.model_copy(update={"error_code": terminal_error}),
                route="terminated",
            )
        projected_observations = tuple(observations[-MAX_TOOL_ATTEMPTS:])
        stalled = stalled_error_code(projected_observations)
        if stalled is not None:
            await context.run.events.emit(
                RuntimeEventType.TOOL_STALLED,
                {
                    "error_code": stalled,
                    "failure_fingerprint": projected_observations[-1].failure_fingerprint,
                    "tool_name": projected_observations[-1].tool_name,
                },
            )
            return NodeResult(
                state=updated.model_copy(update={"error_code": stalled}),
                route="stalled",
            )
        return NodeResult(state=updated, route="observed")


async def _resolve_task_plan_call(
    store: SessionStore | None,
    registry: ToolRegistry,
    session_id: str | None,
    plan_id: str,
    revision: int,
) -> LLMToolCall | None:
    if store is None or session_id is None:
        return None
    record = await store.get_task_plan_tool_call(session_id, plan_id, revision)
    if record is None:
        return None
    registration = registry.resolve(record.tool_name)
    if registration is None or registration.definition.read_only:
        return None
    return LLMToolCall(
        id=record.source_call_id,
        name=record.tool_name,
        arguments_json=json.dumps(
            dict(record.arguments),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ),
    )


class AwaitUserInputNode:
    async def run(
        self, state: FleetOpsAgentState, context: NodeContext
    ) -> NodeResult[FleetOpsAgentState]:
        del context
        if state.awaiting_user_input is None:
            return _invalid(state, "missing_user_input_request")
        response = FleetOpsResponse(
            status=FleetOpsResponseStatus.NEEDS_USER_INPUT,
            user_input_request=state.awaiting_user_input,
            evidence_refs=state.evidence_refs,
            capability_observations=state.capability_observations,
            change_ledger=state.change_ledger,
        )
        return NodeResult(
            state=state.model_copy(update={"response": response}),
            route="done",
        )

class AwaitApprovalNode:
    async def run(
        self, state: FleetOpsAgentState, context: NodeContext
    ) -> NodeResult[FleetOpsAgentState]:
        del context
        if state.awaiting_approval is None:
            return _invalid(state, "missing_approval_request")
        response = FleetOpsResponse(
            status=FleetOpsResponseStatus.NEEDS_APPROVAL,
            approval_request=state.awaiting_approval,
            evidence_refs=state.evidence_refs,
            capability_observations=state.capability_observations,
            change_ledger=state.change_ledger,
        )
        return NodeResult(
            state=state.model_copy(update={"response": response}),
            route="done",
        )


class AwaitPlanApprovalNode:
    async def run(
        self, state: FleetOpsAgentState, context: NodeContext
    ) -> NodeResult[FleetOpsAgentState]:
        del context
        if state.awaiting_plan is None:
            return _invalid(state, "missing_task_plan")
        response = FleetOpsResponse(
            status=FleetOpsResponseStatus.NEEDS_PLAN_APPROVAL,
            task_plan=state.awaiting_plan,
            evidence_refs=state.evidence_refs,
            capability_observations=state.capability_observations,
            change_ledger=state.change_ledger,
        )
        return NodeResult(state=state.model_copy(update={"response": response}), route="done")


class RespondNode:
    async def run(
        self, state: FleetOpsAgentState, context: NodeContext
    ) -> NodeResult[FleetOpsAgentState]:
        if state.final_answer is not None:
            response = FleetOpsResponse(
                status=FleetOpsResponseStatus.ANSWERED,
                answer=state.final_answer,
                evidence_refs=state.evidence_refs,
                capability_observations=state.capability_observations,
                change_ledger=state.change_ledger,
            )
        else:
            error_code = state.error_code or "invalid_agent_state"
            response = project_run_termination(
                state,
                run_id=context.run.run_id,
                error_code=error_code,
            )
        return NodeResult(
            state=state.model_copy(update={"response": response}),
            route="done",
        )


def _invalid(state: FleetOpsAgentState, code: str) -> NodeResult[FleetOpsAgentState]:
    return NodeResult(
        state=state.model_copy(update={"error_code": code}),
        route="invalid_response",
    )


def _duplicate_failure() -> ToolOutcome:
    error = ToolErrorInfo(
        code="duplicate_failed_tool_call",
        category=ToolErrorCategory.VALIDATION,
        safe_message="The same failed Tool call was not executed again",
        retryable=False,
    )
    return ToolOutcome(ToolResult.failed(error), ToolDirective.CONTINUE_REASONING)


def _investigation_limit_failure() -> ToolOutcome:
    error = ToolErrorInfo(
        code="read_only_investigation_limit_reached",
        category=ToolErrorCategory.VALIDATION,
        safe_message="The bounded read-only investigation phase is complete",
        retryable=False,
        issues=(
            ToolValidationIssue(
                code="read_only_investigation_limit_reached",
                path=(),
                message="No more remote investigation calls are available before a change proposal",
                correction=(
                    "Use the collected evidence now: submit the complete controlled plan "
                    "when the requested change is supported, otherwise answer with the "
                    "specific fact that remains unknown."
                ),
            ),
        ),
    )
    return ToolOutcome(ToolResult.failed(error), ToolDirective.CONTINUE_REASONING)


async def _persist_assistant_message(
    store: SessionStore | None,
    session_id: str | None,
    run_id: str,
    message: LLMMessage,
    registry: ToolRegistry,
) -> None:
    if store is None or session_id is None:
        return
    now = datetime.now(timezone.utc)
    message_id = f"m-{uuid4().hex}"
    sequence = len(await store.list_messages(session_id)) + 1
    record = MessageRecord(
        message_id=message_id,
        session_id=session_id,
        run_id=run_id,
        sequence=sequence,
        role=MessageRole.ASSISTANT,
        kind=MessageKind.TOOL_CALLS,
        content=message.content,
        protocol={
            "tool_calls": [call.model_dump(mode="json") for call in message.tool_calls]
        },
        coverage_start_message_id=None,
        coverage_end_message_id=None,
        tail_start_message_id=None,
        created_at=now,
    )
    calls = []
    for call in message.tool_calls:
        try:
            parsed = json.loads(call.arguments_json)
            arguments = parsed if isinstance(parsed, dict) else {"value": parsed}
            digest_source = json.dumps(
                parsed, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            )
        except json.JSONDecodeError:
            arguments = {"raw_arguments_json": call.arguments_json}
            digest_source = call.arguments_json
        definition = registry.resolve(call.name)
        calls.append(
            ToolCallRecord(
                part_id=f"tc-{uuid4().hex}",
                session_id=session_id,
                source_run_id=run_id,
                source_message_id=message_id,
                source_call_id=call.id,
                tool_name=call.name,
                arguments=arguments,
                arguments_digest=hashlib.sha256(digest_source.encode("utf-8")).hexdigest(),
                status=ToolCallStatus.PENDING,
                effect_kind=(
                    definition.definition.effect_kind.value
                    if definition is not None
                    else "unknown"
                ),
                dispatch_started=False,
                operation_run_id=None,
                operation_call_id=None,
                task_plan_id=None,
                task_plan_revision=None,
                action_plan_id=None,
                action_plan_hash=None,
                approval_id=None,
                authorization_id=None,
                grant_id=None,
                result=None,
                error=None,
                artifact_ids=(),
                created_at=now,
                started_at=None,
                completed_at=None,
            )
        )
    await store.append_assistant_message(record, tuple(calls))


async def _persist_plain_message(
    store: SessionStore | None,
    session_id: str | None,
    run_id: str,
    role: MessageRole,
    kind: MessageKind,
    content: str,
    *,
    protocol: dict[str, object] | None = None,
) -> None:
    if store is None or session_id is None:
        return
    sequence = len(await store.list_messages(session_id)) + 1
    await store.append_message(
        MessageRecord(
            message_id=f"m-{uuid4().hex}",
            session_id=session_id,
            run_id=run_id,
            sequence=sequence,
            role=role,
            kind=kind,
            content=content,
            protocol=protocol or {},
            coverage_start_message_id=None,
            coverage_end_message_id=None,
            tail_start_message_id=None,
            created_at=datetime.now(timezone.utc),
        )
    )
