"""Workflow nodes for a Runtime-observed Reason -> Act -> Observe loop."""

from __future__ import annotations

from dataclasses import dataclass
import json

from fleetops.agent_runtime.tools.types import ToolCallIntent
from fleetops.agent_runtime.workflow.node import NodeContext
from fleetops.agent_runtime.workflow.types import NodeResult
from fleetops.llm.types import LLMMessage, LLMRequest, LLMRole, LLMToolSpec

from examples.agents.runtime_react.prompts import REACT_SYSTEM_PROMPT
from examples.agents.runtime_react.schemas import (
    ReactChatResponse,
    TerminationReason,
    ToolObservation,
)
from examples.agents.runtime_react.state import RuntimeReActState


@dataclass(frozen=True, slots=True)
class ReasonNode:
    tool_specs: tuple[LLMToolSpec, ...]

    async def run(
        self, state: RuntimeReActState, context: NodeContext
    ) -> NodeResult[RuntimeReActState]:
        response = await context.call_llm(
            LLMRequest(
                messages=(
                    LLMMessage(role=LLMRole.SYSTEM, content=REACT_SYSTEM_PROMPT),
                    *state.messages,
                ),
                tools=self.tool_specs,
                tool_choice="auto",
                temperature=0.2,
            )
        )

        if response.tool_calls:
            call_ids = tuple(call.id for call in response.tool_calls)
            if len(set(call_ids)) != len(call_ids):
                return NodeResult(
                    state=state.model_copy(
                        update={"error_code": "duplicate_tool_call_id"}
                    ),
                    route="invalid_response",
                )
            assistant_message = LLMMessage(
                role=LLMRole.ASSISTANT,
                content=response.text,
                tool_calls=response.tool_calls,
            )
            return NodeResult(
                state=state.model_copy(
                    update={
                        "messages": state.messages + (assistant_message,),
                        "pending_tool_calls": response.tool_calls,
                    }
                ),
                route="actions",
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
                route="answered",
            )

        return NodeResult(
            state=state.model_copy(update={"error_code": "empty_model_response"}),
            route="invalid_response",
        )


class ActNode:
    async def run(
        self, state: RuntimeReActState, context: NodeContext
    ) -> NodeResult[RuntimeReActState]:
        if not state.pending_tool_calls:
            return NodeResult(state=state, route="observed")

        call = state.pending_tool_calls[0]
        result = await context.tools.invoke(
            ToolCallIntent(
                call_id=call.id,
                tool_name=call.name,
                arguments_json=call.arguments_json,
                requested_by_model=True,
            ),
            context.run,
        )
        observation = ToolObservation(
            call_id=call.id,
            tool_name=call.name,
            status=result.status,
            summary=result.summary,
            error_code=result.error.code if result.error else None,
            evidence_refs=result.evidence_refs,
        )
        model_observation = json.dumps(
            {
                "status": result.status.value,
                "summary": result.summary,
                "error_code": result.error.code if result.error else None,
                "evidence_refs": list(result.evidence_refs),
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        remaining = state.pending_tool_calls[1:]
        next_state = state.model_copy(
            update={
                "messages": state.messages
                + (
                    LLMMessage(
                        role=LLMRole.TOOL,
                        tool_call_id=call.id,
                        content=model_observation,
                    ),
                ),
                "pending_tool_calls": remaining,
                "tool_observations": state.tool_observations + (observation,),
                "evidence_refs": tuple(
                    dict.fromkeys(state.evidence_refs + result.evidence_refs)
                ),
            }
        )
        return NodeResult(
            state=next_state,
            route="more_actions" if remaining else "observed",
            metadata={"tool_name": call.name, "status": result.status.value},
        )


class FinalizeNode:
    async def run(
        self, state: RuntimeReActState, context: NodeContext
    ) -> NodeResult[RuntimeReActState]:
        del context
        if state.final_answer is not None:
            answer = state.final_answer
            reason = TerminationReason.ANSWERED
        else:
            answer = "The model did not return a usable final answer."
            reason = TerminationReason.INVALID_MODEL_OUTPUT
        response = ReactChatResponse(
            answer=answer,
            evidence_refs=state.evidence_refs,
            tool_observations=state.tool_observations,
            termination_reason=reason,
        )
        return NodeResult(
            state=state.model_copy(update={"response": response}),
            route="done",
        )

