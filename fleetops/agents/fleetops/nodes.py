"""Workflow nodes for the governed FleetOps decision-capability loop."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json

from pydantic import ValidationError

from fleetops.agent_runtime.events import RuntimeEventType
from fleetops.agent_runtime.tools.types import (
    ToolCallIntent,
    ToolErrorCategory,
    ToolErrorInfo,
    ToolResult,
    ToolStatus,
)
from fleetops.agent_runtime.workflow.node import NodeContext
from fleetops.agent_runtime.workflow.types import NodeResult
from fleetops.agents.fleetops.context import FleetOpsContextAssembler
from fleetops.agents.fleetops.prompts import SYSTEM_PROMPT
from fleetops.agents.fleetops.schemas import (
    CapabilityObservation,
    FleetOpsResponse,
    FleetOpsResponseStatus,
    UserInputRequest,
)
from fleetops.agents.fleetops.state import FleetOpsAgentState
from fleetops.llm.types import LLMMessage, LLMRequest, LLMRole, LLMToolSpec

REQUEST_USER_INPUT_TOOL = "fleetops_request_user_input"


def request_user_input_spec() -> LLMToolSpec:
    return LLMToolSpec(
        name=REQUEST_USER_INPUT_TOOL,
        description=(
            "Request information or a choice that only the user can provide. "
            "Use only when the task cannot safely continue with available context "
            "or capabilities."
        ),
        input_schema=UserInputRequest.model_json_schema(),
    )


@dataclass(frozen=True, slots=True)
class ReasonNode:
    capability_specs: tuple[LLMToolSpec, ...]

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
                            "当前受治理运行上下文（可信元数据，仅用于选择能力）："
                            + json.dumps(
                                {"environment_id": state.environment_id},
                                ensure_ascii=False,
                                separators=(",", ":"),
                            )
                        ),
                    ),
                    *state.messages,
                ),
                tools=(request_user_input_spec(), *self.capability_specs),
                tool_choice="auto",
                temperature=0.1,
            )
        )

        if response.tool_calls:
            call_ids = tuple(call.id for call in response.tool_calls)
            if len(set(call_ids)) != len(call_ids):
                return _invalid(state, "duplicate_tool_call_id")

            control_calls = tuple(
                call
                for call in response.tool_calls
                if call.name == REQUEST_USER_INPUT_TOOL
            )
            if control_calls:
                if len(control_calls) != 1 or len(response.tool_calls) != 1:
                    return _invalid(state, "mixed_control_and_capability_calls")
                call = control_calls[0]
                try:
                    raw = json.loads(call.arguments_json)
                    if not isinstance(raw, dict):
                        raise ValueError("control arguments must be an object")
                    request = UserInputRequest.model_validate(raw)
                except (json.JSONDecodeError, ValidationError, TypeError, ValueError):
                    return _invalid(state, "invalid_user_input_request")
                messages = state.messages + (
                    LLMMessage(
                        role=LLMRole.ASSISTANT,
                        content=response.text,
                        tool_calls=response.tool_calls,
                    ),
                    LLMMessage(
                        role=LLMRole.TOOL,
                        tool_call_id=call.id,
                        content=json.dumps(
                            {"status": "awaiting_user_input"},
                            separators=(",", ":"),
                        ),
                    ),
                )
                await context.run.events.emit(RuntimeEventType.USER_INPUT_REQUESTED)
                return NodeResult(
                    state=state.model_copy(
                        update={
                            "messages": messages,
                            "awaiting_user_input": request,
                        }
                    ),
                    route="request_user_input",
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
                        "pending_capability_calls": response.tool_calls,
                    }
                ),
                route="capability_calls",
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
class InvokeCapabilityNode:
    assembler: FleetOpsContextAssembler

    async def run(
        self, state: FleetOpsAgentState, context: NodeContext
    ) -> NodeResult[FleetOpsAgentState]:
        if not state.pending_capability_calls:
            return NodeResult(state=state, route="observed")

        call = state.pending_capability_calls[0]
        call_key = _call_key(call.name, call.arguments_json)
        if call_key in state.executed_call_keys:
            result = ToolResult.denied(
                ToolErrorInfo(
                    code="duplicate_call",
                    category=ToolErrorCategory.VALIDATION,
                    safe_message="The same capability call already ran in this turn",
                    retryable=False,
                )
            )
        else:
            result = await context.tools.invoke(
                ToolCallIntent(
                    call_id=call.id,
                    tool_name=call.name,
                    arguments_json=call.arguments_json,
                    requested_by_model=True,
                ),
                context.run,
            )

        model_context, truncated = self.assembler.project_tool_result(result)
        observation = CapabilityObservation(
            call_id=call.id,
            tool_name=call.name,
            status=result.status,
            summary=result.summary,
            model_context=model_context,
            error_code=result.error.code if result.error else None,
            evidence_refs=result.evidence_refs,
            truncated=truncated,
        )
        remaining = state.pending_capability_calls[1:]
        updated = state.model_copy(
            update={
                "messages": state.messages
                + (
                    LLMMessage(
                        role=LLMRole.TOOL,
                        tool_call_id=call.id,
                        content=model_context,
                    ),
                ),
                "pending_capability_calls": remaining,
                "capability_observations": state.capability_observations
                + (observation,),
                "evidence_refs": tuple(
                    dict.fromkeys(state.evidence_refs + result.evidence_refs)
                ),
                "executed_call_keys": (
                    state.executed_call_keys
                    if call_key in state.executed_call_keys
                    else state.executed_call_keys + (call_key,)
                ),
            }
        )
        return NodeResult(
            state=updated,
            route="more_calls" if remaining else "observed",
            metadata={"tool_name": call.name, "status": result.status.value},
        )


class AwaitUserInputNode:
    async def run(
        self, state: FleetOpsAgentState, context: NodeContext
    ) -> NodeResult[FleetOpsAgentState]:
        del context
        request = state.awaiting_user_input
        if request is None:
            return _invalid(state, "missing_user_input_request")
        response = FleetOpsResponse(
            status=FleetOpsResponseStatus.NEEDS_USER_INPUT,
            user_input_request=request,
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
            status = FleetOpsResponseStatus.ANSWERED
            answer = state.final_answer
            error_code = None
        else:
            status = FleetOpsResponseStatus.UNABLE_TO_COMPLETE
            error_code = state.error_code or "invalid_agent_state"
            answer = "无法可靠完成当前请求，请补充信息或稍后重试。"
        response = FleetOpsResponse(
            status=status,
            answer=answer,
            evidence_refs=state.evidence_refs,
            capability_observations=state.capability_observations,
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


def _call_key(tool_name: str, arguments_json: str) -> str:
    try:
        arguments = json.loads(arguments_json)
    except json.JSONDecodeError:
        normalized = arguments_json
    else:
        normalized = json.dumps(
            arguments,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    return hashlib.sha256(f"{tool_name}\n{normalized}".encode("utf-8")).hexdigest()
