"""One task-independent FleetOps Agent loop."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import platform
from uuid import uuid4

from fleetops.agent_runtime.events import RuntimeEventType
from fleetops.agent_runtime.loop import LoopControl
from fleetops.agent_runtime.run_context import RunContext
from fleetops.agent_runtime.runtime import AgentRuntime
from fleetops.agent_runtime.outcome import RunOutcome, RunStatus
from fleetops.agent_runtime.budgets import (
    BudgetExceeded,
    DeadlineInsufficient,
    ModelRequestRejected,
    ModelRetryExhausted,
)
from fleetops.agents.fleetops.completion import (
    CompletionBlocked,
    CompletionGate,
    CompletionProposal,
)
from fleetops.agents.fleetops.context import FleetOpsContextAssembler
from fleetops.agents.fleetops.prompts import SYSTEM_PROMPT
from fleetops.agents.fleetops.schemas import (
    CapabilityObservation,
    FleetOpsResponse,
    FleetOpsResponseStatus,
)
from fleetops.agents.fleetops.session_store import (
    MessageKind,
    MessageRecord,
    MessageRole,
    SessionStore,
)
from fleetops.agents.fleetops.state import FleetOpsAgentState
from fleetops.agents.fleetops.tool_calls import (
    DispatchPhase,
    TERMINAL_TOOL_CALL_STATUSES,
    ToolCallRecord,
    ToolCallStatus,
)
from fleetops.agents.fleetops.run_termination import project_run_termination
from fleetops.application.services.change_ledger import append_tool_result
from fleetops.application.services.interaction_service import InteractionRequest, InteractionKind
from fleetops.application.services.skill_service import SkillService
from fleetops.llm.types import LLMMessage, LLMRequest, LLMRole, LLMToolCall, LLMToolSpec
from fleetops.tools.core.registry import ToolRegistry
from fleetops.tools.core.runtime import ToolRuntime
from fleetops.tools.core.types import ToolCallIntent


COMPLETION_TOOL = "fleetops_submit_completion"


def completion_tool_spec() -> LLMToolSpec:
    """Return the one fixed completion Tool shared by runtime and preflight."""

    return LLMToolSpec(
        name=COMPLETION_TOOL,
        description=(
            "Submit the only final result for this user turn. This Tool is mandatory "
            "for every final answer and must be called alone. Use informational for "
            "answers or read-only reports, success only for fully completed and verified "
            "actions, partial for useful incomplete results, and blocked when work cannot "
            "safely continue. Reference only IDs present in Tool results."
        ),
        input_schema=CompletionProposal.model_json_schema(),
        presentation_text_field="answer",
    )


@dataclass(frozen=True, slots=True)
class AgentLoop:
    runtime: AgentRuntime
    tools: ToolRuntime
    registry: ToolRegistry
    tool_names: tuple[str, ...]
    assembler: FleetOpsContextAssembler
    session_store: SessionStore | None
    skills: SkillService | None = None
    completion_gate: CompletionGate = CompletionGate()

    async def run(
        self, initial: FleetOpsAgentState, context: RunContext
    ) -> RunOutcome[FleetOpsAgentState]:
        state = initial
        last = "reason"
        protocol_failures = 0
        try:
            while True:
                context.cancellation.raise_if_cancelled()
                request = await self._request(state, context)
                response = await self.runtime.call_model(request, context)
                if response.tool_calls:
                    completion_calls = tuple(
                        item for item in response.tool_calls if item.name == COMPLETION_TOOL
                    )
                    domain_calls = tuple(
                        item for item in response.tool_calls if item.name != COMPLETION_TOOL
                    )
                    if completion_calls and domain_calls or len(completion_calls) > 1:
                        protocol_failures += 1
                        if protocol_failures > 1:
                            state = self._protocol_failure_response(state, context)
                            return self._outcome(state, context, last_node="completion_protocol")
                        state = self._observe_protocol_failure(
                            state, "completion_must_be_submitted_alone"
                        )
                        continue
                    if completion_calls:
                        control, state = await self._complete(
                            state, completion_calls[0], context
                        )
                        if control is LoopControl.CONTINUE:
                            protocol_failures += 1
                            if protocol_failures > 1:
                                state = self._protocol_failure_response(state, context)
                                return self._outcome(
                                    state, context, last_node="completion_protocol"
                                )
                            continue
                        return self._outcome(state, context, last_node="completion")
                    control, state = await self._invoke(
                        state, domain_calls, response.text, response.reasoning_text, context
                    )
                    last = "tool"
                    if control is LoopControl.SUSPEND:
                        return self._outcome(state, context, last_node=last)
                    continue
                protocol_failures += 1
                if protocol_failures > 1:
                    state = self._protocol_failure_response(state, context)
                    return self._outcome(state, context, last_node="completion_protocol")
                state = self._observe_protocol_failure(
                    state, "structured_completion_required"
                )
        except asyncio.CancelledError:
            await context.events.emit(RuntimeEventType.RUN_CANCELLED)
            raise
        except BudgetExceeded as exc:
            return await self._terminate(
                state,
                context,
                last,
                code="budget_exceeded",
                status=RunStatus.BUDGET_EXCEEDED,
                message=f"Budget exceeded: {exc.dimension}",
            )
        except DeadlineInsufficient:
            return await self._terminate(
                state,
                context,
                last,
                code="deadline_insufficient",
                status=RunStatus.DEADLINE_INSUFFICIENT,
                message="Insufficient time to start another model call",
            )
        except ModelRetryExhausted:
            return await self._terminate(
                state,
                context,
                last,
                code="model_retry_exhausted",
                status=RunStatus.MODEL_RETRY_EXHAUSTED,
                message="Model provider retries were exhausted",
            )
        except ModelRequestRejected as exc:
            return await self._terminate(
                state,
                context,
                last,
                code=exc.error_code,
                status=RunStatus.MODEL_REQUEST_REJECTED,
                message=exc.safe_message,
            )
        except Exception as exc:
            state = self._runtime_failure_response(state, context, exc)
            return RunOutcome(
                status=RunStatus.FAILED, state=state, last_node=last,
                error_code=type(exc).__name__, error_message=str(exc),
                budget=context.budget.snapshot(),
            )

    async def _terminate(
        self,
        state: FleetOpsAgentState,
        context: RunContext,
        last_node: str,
        *,
        code: str,
        status: RunStatus,
        message: str,
    ) -> RunOutcome[FleetOpsAgentState]:
        response = project_run_termination(
            state, run_id=context.run_id, error_code=code
        )
        return RunOutcome(
            status=status,
            state=state.model_copy(update={"error_code": code, "response": response}),
            last_node=last_node,
            error_code=code,
            error_message=message,
            budget=context.budget.snapshot(),
        )

    async def _request(
        self, state: FleetOpsAgentState, context: RunContext
    ) -> LLMRequest:
        instructions = self.assembler.project_instructions(state.workspace_root)
        fixed = [
            LLMMessage(role=LLMRole.SYSTEM, content=SYSTEM_PROMPT),
            LLMMessage(
                role=LLMRole.SYSTEM,
                content=await self._trusted_environment(state, context),
            ),
        ]
        if instructions:
            fixed.append(LLMMessage(role=LLMRole.SYSTEM, content=instructions))
        for item in context.spec.plugin_instructions:
            fixed.append(LLMMessage(
                role=LLMRole.SYSTEM,
                content=str(item.get("text", "")),
            ))
        if self.skills is not None:
            catalog = self.skills.render_catalog(
                await self.skills.catalog_for_run(context.run_id)
            )
            if catalog is not None:
                fixed.append(LLMMessage(role=LLMRole.SYSTEM, content=catalog))
        task_record = await self._current_task_record(context)
        if task_record is not None:
            fixed.append(LLMMessage(
                role=LLMRole.SYSTEM,
                content="Current optional task record (semantic context only; it grants no permission):\n"
                + task_record.content.model_dump_json(),
            ))
        specs = self.registry.get_llm_specs(self.tool_names) + (completion_tool_spec(),)
        fixed_messages = tuple(fixed)
        history = state.messages
        compaction_applied = False
        context_window = self.runtime.llm_for(context.spec.model_id).capabilities.context_window_tokens
        if self.assembler.needs_compaction(
            history,
            context_window_tokens=context_window,
            max_output_tokens=None,
            fixed_messages=fixed_messages,
            tools=specs,
        ):
            compacted, protected_call_ids = await self._compact(
                state, context, context_window
            )
            if compacted is None:
                raise RuntimeError("context_compaction_failed")
            history = self.assembler.project_compacted_history(
                history,
                summary=compacted.summary,
                context_window_tokens=context_window,
                max_output_tokens=None,
                fixed_messages=fixed_messages,
                tools=specs,
                protected_call_ids=protected_call_ids,
            )
            compaction_applied = True
            await context.events.emit(
                RuntimeEventType.CONTEXT_PACKET_DROPPED,
                {"reason_code": "llm_history_compaction"},
            )
            if compacted.created:
                await self._persist_compaction(compacted, context)
        request_messages = fixed_messages + history
        if not self.assembler.fits_request(
            request_messages,
            specs,
            context_window_tokens=context_window,
            max_output_tokens=None,
        ):
            raise RuntimeError("context_window_too_small")
        fixed_tokens, history_tokens, tool_tokens, usable = self.assembler.request_telemetry(
            fixed_messages=fixed_messages,
            history=history,
            tools=specs,
            context_window_tokens=context_window,
            max_output_tokens=None,
        )
        await context.events.emit(
            RuntimeEventType.CONTEXT_USAGE_UPDATED,
            {
                "llm_call_index": context.budget.snapshot().llm_calls + 1,
                "estimated_input_tokens": fixed_tokens + history_tokens + tool_tokens,
                "fixed_tokens": fixed_tokens,
                "history_tokens": history_tokens,
                "tool_schema_tokens": tool_tokens,
                "usable_input_tokens": usable,
                "context_window_tokens": context_window,
                "compaction_applied": compaction_applied,
            },
        )
        return LLMRequest(
            messages=request_messages,
            tools=specs, tool_choice="auto", temperature=0.1,
        )

    async def _current_task_record(self, context: RunContext):
        if self.session_store is None or context.session_id is None:
            return None
        records = await self.session_store.list_messages(context.session_id)
        root = next(
            (
                item.message_id
                for item in reversed(records)
                if item.role is MessageRole.USER
            ),
            None,
        )
        if root is None:
            return None
        return await self.session_store.get_latest_task_record(
            context.session_id, root
        )

    async def _trusted_environment(
        self, state: FleetOpsAgentState, context: RunContext
    ) -> str:
        session = (
            await self.session_store.get_session(context.session_id)
            if self.session_store is not None and context.session_id is not None
            else None
        )
        values = {
            "environment_id": state.environment_id,
            "platform": platform.system().lower(),
            "workspace_root": state.workspace_root or "",
            "workspace_is_git": bool(
                state.workspace_root
                and __import__("pathlib").Path(state.workspace_root, ".git").exists()
            ),
            "session_mode": session.mode.value if session else "ephemeral",
            "machine_scope": list(session.machine_scope) if session else [],
            "scope_revision": session.scope_revision if session else 1,
            "config_revision": session.config_revision if session else 1,
            "current_date": datetime.now().astimezone().date().isoformat(),
            "timezone": str(datetime.now().astimezone().tzinfo),
        }
        return "<trusted_environment>\n" + "\n".join(
            f"{key}: {json.dumps(value, ensure_ascii=False) if isinstance(value, (list, bool)) else value}"
            for key, value in values.items()
        ) + "\n</trusted_environment>"

    async def _compact(
        self,
        state: FleetOpsAgentState,
        context: RunContext,
        context_window_tokens: int | None,
    ):
        if self.session_store is None or context.session_id is None:
            return None, ()
        records = await self.session_store.list_messages(context.session_id)
        facts, protected_call_ids = await self._protected_facts(state, context)

        async def summarize(prompt: str, max_tokens: int) -> str:
            response = await self.runtime.call_model(
                LLMRequest(
                    messages=(LLMMessage(role=LLMRole.USER, content=prompt),),
                    tools=(), tool_choice="none", temperature=0.0,
                    max_output_tokens=max_tokens,
                ),
                context,
            )
            if response.tool_calls or response.text is None:
                return ""
            return response.text

        compacted = await self.assembler.compact(
            records,
            context_window_tokens=context_window_tokens,
            max_output_tokens=None,
            protected_facts=facts,
            protected_call_ids=protected_call_ids,
            summarize=summarize,
        )
        return compacted, protected_call_ids

    async def _protected_facts(
        self, state: FleetOpsAgentState, context: RunContext
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        assert self.session_store is not None and context.session_id is not None
        session = await self.session_store.get_session(context.session_id)
        calls = await self.session_store.list_tool_calls(context.session_id)
        unresolved = tuple(
            item for item in calls if item.status not in TERMINAL_TOOL_CALL_STATUSES
        )
        interactions = tuple(
            item for item in await self.session_store.list_interactions(context.session_id)
            if item.status.value == "pending"
        )
        facts: list[str] = []
        task_record = await self._current_task_record(context)
        if session is not None:
            facts.append("session_scope=" + json.dumps(
                {
                    "mode": session.mode.value,
                    "workspace_root": session.workspace_root,
                    "machine_scope": list(session.machine_scope),
                    "scope_revision": session.scope_revision,
                    "config_revision": session.config_revision,
                },
                ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            ))
        if unresolved:
            facts.append("unresolved_tool_calls=" + json.dumps([
                {
                    "call_id": item.source_call_id,
                    "tool_name": item.tool_name,
                    "status": item.status.value,
                    "prepared_action_id": item.prepared_action_id,
                    "prepared_action_hash": item.prepared_action_hash,
                    "interaction_id": item.interaction_id,
                }
                for item in unresolved
            ], ensure_ascii=False, sort_keys=True, separators=(",", ":")))
        if interactions:
            facts.append("pending_interactions=" + json.dumps([
                {
                    "interaction_id": item.interaction_id,
                    "source_call_id": item.source_call_id,
                    "prepared_action_id": item.prepared_action_id,
                    "prepared_action_hash": item.prepared_action_hash,
                }
                for item in interactions
            ], ensure_ascii=False, sort_keys=True, separators=(",", ":")))
        if task_record is not None:
            facts.append(
                "task_record=" + task_record.content.model_dump_json()
            )
        if state.evidence_refs:
            facts.append("artifact_refs=" + json.dumps(
                list(state.evidence_refs), separators=(",", ":")
            ))
        return tuple(facts), tuple(item.source_call_id for item in unresolved)

    async def _persist_compaction(self, result, context: RunContext) -> None:
        assert self.session_store is not None and context.session_id is not None
        records = await self.session_store.list_messages(context.session_id)
        await self.session_store.append_message(MessageRecord(
            message_id=f"m-{uuid4().hex}", session_id=context.session_id,
            run_id=context.run_id, sequence=len(records) + 1,
            role=MessageRole.SYSTEM, kind=MessageKind.COMPACTION,
            content=result.summary,
            protocol={"strategy": "llm_structured_summary_v1"},
            coverage_start_message_id=result.coverage_start_message_id,
            coverage_end_message_id=result.coverage_end_message_id,
            tail_start_message_id=result.tail_start_message_id,
            created_at=datetime.now(timezone.utc),
        ))

    async def _invoke(
        self, state: FleetOpsAgentState, calls: tuple[LLMToolCall, ...],
        text: str | None, reasoning: str | None, context: RunContext,
    ) -> tuple[LoopControl, FleetOpsAgentState]:
        assistant = LLMMessage(
            role=LLMRole.ASSISTANT,
            content=text,
            reasoning_content=reasoning,
            tool_calls=calls,
        )
        await self._persist_assistant(assistant, context)
        outcomes = await self.tools.invoke_many(tuple(
            ToolCallIntent(item.id, item.name, item.arguments_json) for item in calls
        ), context)
        messages = list(state.messages) + [assistant]
        observations = list(state.capability_observations)
        evidence = list(state.evidence_refs)
        ledger = state.change_ledger
        interaction: InteractionRequest | None = None
        for call, outcome in zip(calls, outcomes, strict=True):
            model_context, truncated = self.assembler.project_tool_outcome(outcome)
            if isinstance(outcome.interaction, InteractionRequest):
                interaction = outcome.interaction
            else:
                messages.append(LLMMessage(
                    role=LLMRole.TOOL, tool_call_id=call.id, content=model_context
                ))
                await self._persist_tool_result(call.id, model_context, context)
            result = outcome.result
            observations.append(CapabilityObservation(
                call_id=call.id, tool_name=call.name, status=result.status,
                summary=result.summary, model_context=model_context,
                error=self.assembler.project_tool_error(result.error),
                evidence_refs=result.artifact_refs, truncated=truncated,
                argument_digest=hashlib.sha256(call.arguments_json.encode()).hexdigest(),
            ))
            evidence.extend(result.artifact_refs)
            ledger = append_tool_result(
                ledger, call_id=call.id, tool_name=call.name,
                status=result.status.value, summary=result.summary,
                data=dict(result.data),
            )
        update = {
            "messages": tuple(messages), "pending_tool_calls": (),
            "capability_observations": tuple(observations),
            "evidence_refs": tuple(dict.fromkeys(evidence)), "change_ledger": ledger,
            "awaiting_interaction": interaction,
        }
        if interaction is not None:
            status = (FleetOpsResponseStatus.NEEDS_APPROVAL
                      if interaction.kind is InteractionKind.APPROVAL
                      else FleetOpsResponseStatus.NEEDS_USER_INPUT)
            update["response"] = FleetOpsResponse(
                status=status, interaction_request=interaction,
                evidence_refs=tuple(dict.fromkeys(evidence)),
                capability_observations=tuple(observations), change_ledger=ledger,
            )
            return LoopControl.SUSPEND, state.model_copy(update=update)
        return LoopControl.CONTINUE, state.model_copy(update=update)

    async def _complete(
        self, state: FleetOpsAgentState, call: LLMToolCall, context: RunContext
    ) -> tuple[LoopControl, FleetOpsAgentState]:
        try:
            proposal = CompletionProposal.model_validate_json(call.arguments_json)
            calls = (
                await self.session_store.list_tool_calls(context.session_id)
                if self.session_store is not None and context.session_id is not None else ()
            )
            interactions = ()
            facts = ()
            actions = []
            if self.session_store is not None and context.session_id is not None:
                records = await self.session_store.list_messages(context.session_id)
                root = next(
                    item.message_id for item in reversed(records)
                    if item.role is MessageRole.USER
                )
                calls = tuple(item for item in calls if item.root_user_message_id == root)
                interactions = tuple(
                    item for item in await self.session_store.list_interactions(context.session_id)
                    if item.root_user_message_id == root
                )
                action_ids = tuple(
                    item.prepared_action_id for item in calls if item.prepared_action_id
                )
                actions = [
                    action for action_id in action_ids
                    if (action := await self.session_store.get_prepared_action(action_id)) is not None
                ]
                facts = tuple(
                    item for item in await self.session_store.list_verification_facts(context.session_id)
                    if item.prepared_action_id in action_ids
                )
            accepted = self.completion_gate(
                proposal, tool_calls=calls, interactions=interactions,
                verification_facts=facts,
                required_contracts=tuple(item.verification_contract for item in actions),
                prepared_actions=tuple(actions),
            )
        except (ValueError, CompletionBlocked) as exc:
            reason = getattr(exc, "reasons", ("invalid_completion_proposal",))
            assistant = LLMMessage(role=LLMRole.ASSISTANT, tool_calls=(call,))
            observation = LLMMessage(
                role=LLMRole.TOOL, tool_call_id=call.id,
                content=json.dumps({"status": "completion_blocked", "reasons": reason}),
            )
            return LoopControl.CONTINUE, state.model_copy(
                update={"messages": state.messages + (assistant, observation)}
            )
        response = FleetOpsResponse(
            status=(FleetOpsResponseStatus.ANSWERED
                    if accepted.outcome.value in {"success", "informational"}
                    else FleetOpsResponseStatus.UNABLE_TO_COMPLETE),
            answer=accepted.answer, evidence_refs=accepted.evidence_refs,
            capability_observations=state.capability_observations,
            change_ledger=state.change_ledger,
            completion_outcome=accepted.outcome.value,
            **({"error_code": "completion_blocked",
                "termination": {"run_id": context.run_id,
                                "prepared_action_created": False,
                                "remote_write_state": "unknown"}}
               if accepted.outcome.value in {"partial", "blocked"} else {}),
        )
        await self._persist_text(accepted.answer, context)
        return LoopControl.STOP, state.model_copy(update={
            "response": response,
            "messages": state.messages + (
                LLMMessage(role=LLMRole.ASSISTANT, content=accepted.answer),
            ),
        })

    def _observe_protocol_failure(
        self, state: FleetOpsAgentState, code: str
    ) -> FleetOpsAgentState:
        return state.model_copy(update={
            "messages": state.messages + (LLMMessage(
                role=LLMRole.SYSTEM,
                content=json.dumps({"status": "completion_blocked", "reason": code}),
            ),)
        })

    @staticmethod
    def _protocol_failure_response(
        state: FleetOpsAgentState, context: RunContext
    ) -> FleetOpsAgentState:
        return state.model_copy(update={
            "error_code": "completion_protocol_failed",
            "response": FleetOpsResponse(
                status=FleetOpsResponseStatus.UNABLE_TO_COMPLETE,
                answer=(
                    "本轮未能生成符合协议的最终结果。会话仍可继续，请重新提交请求。"
                ),
                evidence_refs=state.evidence_refs,
                capability_observations=state.capability_observations,
                change_ledger=state.change_ledger,
                error_code="completion_protocol_failed",
                termination={
                    "run_id": context.run_id,
                    "prepared_action_created": False,
                    "remote_write_state": "not_started",
                },
            ),
        })

    @staticmethod
    def _runtime_failure_response(
        state: FleetOpsAgentState, context: RunContext, exc: Exception
    ) -> FleetOpsAgentState:
        reference = f"{context.run_id}:{type(exc).__name__}"
        return state.model_copy(update={
            "error_code": "runtime_internal_failure",
            "response": FleetOpsResponse(
                status=FleetOpsResponseStatus.UNABLE_TO_COMPLETE,
                answer=(
                    "本轮未能完成，因为内部运行时发生错误。会话仍可继续。"
                    f"参考号：{reference}"
                ),
                evidence_refs=state.evidence_refs,
                capability_observations=state.capability_observations,
                change_ledger=state.change_ledger,
                error_code="runtime_internal_failure",
                termination={
                    "run_id": context.run_id,
                    "prepared_action_created": False,
                    "remote_write_state": "unknown",
                },
            ),
        })

    async def _persist_assistant(self, message: LLMMessage, context: RunContext) -> None:
        if self.session_store is None or context.session_id is None:
            return
        records = await self.session_store.list_messages(context.session_id)
        root = next(item.message_id for item in reversed(records) if item.role is MessageRole.USER)
        record = MessageRecord(
            message_id=f"m-{uuid4().hex}", session_id=context.session_id,
            run_id=context.run_id, sequence=len(records) + 1,
            role=MessageRole.ASSISTANT, kind=MessageKind.TOOL_CALLS,
            content=message.content,
            protocol={
                "tool_calls": [item.model_dump(mode="json") for item in message.tool_calls],
                **({"reasoning_content": message.reasoning_content} if message.reasoning_content else {}),
            },
            coverage_start_message_id=None, coverage_end_message_id=None,
            tail_start_message_id=None, created_at=datetime.now(timezone.utc),
        )
        calls = tuple(ToolCallRecord(
            part_id=f"tc-{uuid4().hex}", session_id=context.session_id,
            source_run_id=context.run_id, source_message_id=record.message_id,
            root_user_message_id=root, source_call_id=item.id, tool_name=item.name,
            arguments=json.loads(item.arguments_json),
            arguments_digest=hashlib.sha256(item.arguments_json.encode()).hexdigest(),
            status=ToolCallStatus.PROPOSED, effect_kind=(
                self.registry.resolve(item.name).definition.effect_kind.value
                if self.registry.resolve(item.name) else "unknown"),
            dispatch_phase=DispatchPhase.NOT_CLAIMED, dispatch_token=None,
            operation_run_id=None, operation_call_id=None,
            prepared_action_id=None, prepared_action_hash=None, interaction_id=None,
            approval_id=None, authorization_id=None, grant_id=None, receipt_id=None,
            verification_fact_ids=(), result=None, error=None, artifact_ids=(),
            created_at=datetime.now(timezone.utc), started_at=None, completed_at=None,
        ) for item in message.tool_calls)
        await self.session_store.append_assistant_message(record, calls)

    async def _persist_tool_result(
        self, call_id: str, content: str, context: RunContext
    ) -> None:
        await self._append_message(MessageRole.TOOL, MessageKind.TOOL_RESULT, content,
                                   context, {"tool_call_id": call_id})

    async def _persist_text(self, content: str, context: RunContext) -> None:
        await self._append_message(MessageRole.ASSISTANT, MessageKind.TEXT, content, context, {})

    async def _append_message(
        self, role: MessageRole, kind: MessageKind, content: str,
        context: RunContext, protocol: dict[str, object],
    ) -> None:
        if self.session_store is None or context.session_id is None:
            return
        sequence = len(await self.session_store.list_messages(context.session_id)) + 1
        await self.session_store.append_message(MessageRecord(
            message_id=f"m-{uuid4().hex}", session_id=context.session_id,
            run_id=context.run_id, sequence=sequence, role=role, kind=kind,
            content=content, protocol=protocol, coverage_start_message_id=None,
            coverage_end_message_id=None, tail_start_message_id=None,
            created_at=datetime.now(timezone.utc),
        ))

    @staticmethod
    def _outcome(
        state: FleetOpsAgentState, context: RunContext, *, last_node: str
    ) -> RunOutcome[FleetOpsAgentState]:
        return RunOutcome(
            status=RunStatus.COMPLETED, state=state, last_node=last_node,
            error_code=None, error_message=None,
            budget=context.budget.snapshot(),
        )
