"""Generic reasoning and Tool invocation nodes for FleetOps."""

from __future__ import annotations

from dataclasses import dataclass
import json

from fleetops.agent_runtime.events import RuntimeEventType
from fleetops.agent_runtime.workflow.node import NodeContext
from fleetops.agent_runtime.workflow.types import NodeResult
from fleetops.agents.fleetops.context import FleetOpsContextAssembler
from fleetops.agents.fleetops.convergence import (
    READ_ONLY_INVESTIGATION_LIMIT,
    argument_digest,
    is_duplicate_failed_call,
    read_only_investigation_count,
    record_attempt,
    stalled_error_code,
)
from fleetops.agents.fleetops.prompts import SYSTEM_PROMPT
from fleetops.agents.fleetops.schemas import (
    CapabilityObservation,
    FleetOpsResponse,
    FleetOpsResponseStatus,
)
from fleetops.agents.fleetops.state import FleetOpsAgentState
from fleetops.agents.fleetops.run_termination import project_run_termination
from fleetops.llm.types import LLMMessage, LLMRequest, LLMRole
from fleetops.tools.core.registry import ToolRegistry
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


@dataclass(frozen=True, slots=True)
class ReasonNode:
    tool_registry: ToolRegistry
    tool_names: tuple[str, ...]
    assembler: FleetOpsContextAssembler

    async def run(
        self, state: FleetOpsAgentState, context: NodeContext
    ) -> NodeResult[FleetOpsAgentState]:
        if state.error_code is not None:
            return NodeResult(state=state, route="invalid_response")
        history, compacted = self.assembler.select_history(
            state.messages,
            state.tool_attempts,
            state.evidence_refs,
        )
        if compacted:
            await context.run.events.emit(
                RuntimeEventType.CONTEXT_PACKET_DROPPED,
                {"reason_code": "deterministic_history_compaction"},
            )
        response = await context.call_llm(
            LLMRequest(
                messages=(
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
                    *history,
                ),
                tools=self.tool_registry.get_llm_specs(self.tool_names),
                tool_choice="auto",
                temperature=0.1,
            )
        )
        if response.tool_calls:
            call_ids = tuple(call.id for call in response.tool_calls)
            if len(set(call_ids)) != len(call_ids):
                return _invalid(state, "duplicate_tool_call_id")
            assistant = LLMMessage(
                role=LLMRole.ASSISTANT,
                content=response.text,
                tool_calls=response.tool_calls,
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


@dataclass(frozen=True, slots=True)
class InvokeToolNode:
    tool_registry: ToolRegistry
    assembler: FleetOpsContextAssembler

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
            - read_only_investigation_count(state.tool_attempts),
        )
        for call, digest in zip(calls, digests, strict=True):
            registration = self.tool_registry.resolve(call.name)
            progress_kind = (
                registration.definition.progress_kind
                if registration is not None
                else ToolProgressKind.NONE
            )
            if is_duplicate_failed_call(state.tool_attempts, digest):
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
            fresh_outcomes = await context.tools.invoke_many(tuple(fresh), context.run)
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
        awaiting = None
        awaiting_approval = None
        terminal_error = None
        attempts = state.tool_attempts
        for call, outcome, digest in zip(calls, outcomes, digests, strict=True):
            registration = self.tool_registry.resolve(call.name)
            definition = registration.definition if registration is not None else None
            attempts = record_attempt(
                attempts,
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
            model_context, truncated = self.assembler.project_tool_outcome(outcome)
            result = outcome.result
            messages.append(
                LLMMessage(
                    role=LLMRole.TOOL,
                    tool_call_id=call.id,
                    content=model_context,
                )
            )
            observations.append(
                CapabilityObservation(
                    call_id=call.id,
                    tool_name=call.name,
                    status=result.status,
                    summary=result.summary,
                    model_context=model_context,
                    error=self.assembler.project_tool_error(result.error),
                    evidence_refs=result.evidence_refs,
                    truncated=truncated,
                )
            )
            evidence_refs.extend(result.evidence_refs)
            if outcome.directive is ToolDirective.AWAIT_USER_INPUT:
                awaiting = outcome.directive_payload
            elif outcome.directive is ToolDirective.AWAIT_APPROVAL:
                awaiting_approval = outcome.directive_payload
            registration = self.tool_registry.resolve(call.name)
            if (
                registration is not None
                and not registration.definition.read_only
                and result.status is ToolStatus.DENIED
                and result.error is not None
                and result.error.category is ToolErrorCategory.PERMISSION
            ):
                terminal_error = result.error.code

        updated = state.model_copy(
            update={
                "messages": tuple(messages),
                "pending_tool_calls": (),
                "capability_observations": tuple(observations),
                "evidence_refs": tuple(dict.fromkeys(evidence_refs)),
                "awaiting_user_input": awaiting,
                "awaiting_approval": awaiting_approval,
                "tool_attempts": attempts,
            }
        )
        if awaiting is not None:
            await context.run.events.emit(RuntimeEventType.USER_INPUT_REQUESTED)
            return NodeResult(state=updated, route="await_user_input")
        if awaiting_approval is not None:
            return NodeResult(state=updated, route="await_approval")
        if terminal_error is not None:
            return NodeResult(
                state=updated.model_copy(update={"error_code": terminal_error}),
                route="terminated",
            )
        stalled = stalled_error_code(attempts)
        if stalled is not None:
            await context.run.events.emit(
                RuntimeEventType.TOOL_STALLED,
                {
                    "error_code": stalled,
                    "failure_fingerprint": attempts[-1].failure_fingerprint,
                    "tool_name": attempts[-1].tool_name,
                },
            )
            return NodeResult(
                state=updated.model_copy(update={"error_code": stalled}),
                route="stalled",
            )
        return NodeResult(state=updated, route="observed")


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
        )
        return NodeResult(
            state=state.model_copy(update={"response": response}),
            route="done",
        )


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
