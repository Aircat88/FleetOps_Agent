"""Generic reasoning and Tool invocation nodes for FleetOps."""

from __future__ import annotations

from dataclasses import dataclass
import json

from fleetops.agent_runtime.events import RuntimeEventType
from fleetops.agent_runtime.workflow.node import NodeContext
from fleetops.agent_runtime.workflow.types import NodeResult
from fleetops.agents.fleetops.context import FleetOpsContextAssembler
from fleetops.agents.fleetops.prompts import SYSTEM_PROMPT
from fleetops.agents.fleetops.schemas import (
    CapabilityObservation,
    FleetOpsResponse,
    FleetOpsResponseStatus,
)
from fleetops.agents.fleetops.state import FleetOpsAgentState
from fleetops.llm.types import LLMMessage, LLMRequest, LLMRole
from fleetops.tools.core.registry import ToolRegistry
from fleetops.tools.core.types import ToolCallIntent, ToolDirective


@dataclass(frozen=True, slots=True)
class ReasonNode:
    tool_registry: ToolRegistry
    tool_names: tuple[str, ...]

    async def run(
        self, state: FleetOpsAgentState, context: NodeContext
    ) -> NodeResult[FleetOpsAgentState]:
        response = await context.call_llm(
            LLMRequest(
                messages=(
                    LLMMessage(role=LLMRole.SYSTEM, content=SYSTEM_PROMPT),
                    LLMMessage(
                        role=LLMRole.SYSTEM,
                        content=(
                            "当前受治理运行上下文（可信元数据）："
                            + json.dumps(
                                {"environment_id": state.environment_id},
                                ensure_ascii=False,
                                separators=(",", ":"),
                            )
                        ),
                    ),
                    *state.messages,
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
    assembler: FleetOpsContextAssembler

    async def run(
        self, state: FleetOpsAgentState, context: NodeContext
    ) -> NodeResult[FleetOpsAgentState]:
        calls = state.pending_tool_calls
        if not calls:
            return NodeResult(state=state, route="observed")
        outcomes = await context.tools.invoke_many(
            tuple(
                ToolCallIntent(
                    call_id=call.id,
                    tool_name=call.name,
                    arguments_json=call.arguments_json,
                    requested_by_model=True,
                )
                for call in calls
            ),
            context.run,
        )
        if len(outcomes) != len(calls):
            return _invalid(state, "tool_outcome_count_mismatch")

        messages = list(state.messages)
        observations = list(state.capability_observations)
        evidence_refs = list(state.evidence_refs)
        awaiting = None
        awaiting_approval = None
        for call, outcome in zip(calls, outcomes, strict=True):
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
                    error_code=result.error.code if result.error else None,
                    evidence_refs=result.evidence_refs,
                    truncated=truncated,
                )
            )
            evidence_refs.extend(result.evidence_refs)
            if outcome.directive is ToolDirective.AWAIT_USER_INPUT:
                awaiting = outcome.directive_payload
            elif outcome.directive is ToolDirective.AWAIT_APPROVAL:
                awaiting_approval = outcome.directive_payload

        updated = state.model_copy(
            update={
                "messages": tuple(messages),
                "pending_tool_calls": (),
                "capability_observations": tuple(observations),
                "evidence_refs": tuple(dict.fromkeys(evidence_refs)),
                "awaiting_user_input": awaiting,
                "awaiting_approval": awaiting_approval,
            }
        )
        if awaiting is not None:
            await context.run.events.emit(RuntimeEventType.USER_INPUT_REQUESTED)
            return NodeResult(state=updated, route="await_user_input")
        if awaiting_approval is not None:
            return NodeResult(state=updated, route="await_approval")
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
        del context
        if state.final_answer is not None:
            response = FleetOpsResponse(
                status=FleetOpsResponseStatus.ANSWERED,
                answer=state.final_answer,
                evidence_refs=state.evidence_refs,
                capability_observations=state.capability_observations,
            )
        else:
            response = FleetOpsResponse(
                status=FleetOpsResponseStatus.UNABLE_TO_COMPLETE,
                answer="无法可靠完成当前请求，请补充信息或稍后重试。",
                evidence_refs=state.evidence_refs,
                capability_observations=state.capability_observations,
                error_code=state.error_code or "invalid_agent_state",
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
