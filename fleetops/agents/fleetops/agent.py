"""Stateless FleetOpsAgent product facade."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
import json
from uuid import uuid4

from fleetops.agent_runtime.agent import AgentDescriptor
from fleetops.agent_runtime.run_context import RunContext
from fleetops.agent_runtime.runtime import AgentRuntime
from fleetops.agent_runtime.workflow.definition import WorkflowDefinition
from fleetops.agent_runtime.workflow.types import RunOutcome, RuntimeConfigurationError
from fleetops.agents.fleetops.context import FleetOpsContextAssembler
from fleetops.agents.fleetops.message_history import collapse_suspended_call_history
from fleetops.agents.fleetops.plan import TaskPlanStatus
from fleetops.agents.fleetops.prompts import PROMPT_VERSION
from fleetops.agents.fleetops.schemas import FleetOpsRequest
from fleetops.agents.fleetops.state import FleetOpsAgentState
from fleetops.agents.fleetops.session_store import (
    MessageKind,
    MessageRecord,
    MessageRole,
    SessionStore,
)
from fleetops.agents.fleetops.schemas import CapabilityObservation
from fleetops.agents.fleetops.convergence import (
    argument_digest,
    enrich_observation,
    has_unknown_effect,
)
from fleetops.agents.fleetops.run_termination import project_run_termination
from fleetops.application.services.action_plan_service import (
    ApprovalRecord,
    ExecutionAuthorization,
)
from fleetops.agents.fleetops.workflow import build_fleetops_workflow
from fleetops.application.services.run_audit import RunAuditContext, RunAuditService
from fleetops.application.services.change_ledger import append_tool_result
from fleetops.llm.types import LLMMessage, LLMRole, LLMToolCall
from fleetops.tools.core.registry import ToolRegistry
from fleetops.tools.core.runtime import ToolRuntime
from fleetops.tools.core.types import (
    ToolConvergenceGroup,
    ToolEffectKind,
    ToolProgressKind,
)

AGENT_ID = "fleetops"
AGENT_VERSION = "4.1.0"


@dataclass(frozen=True, slots=True)
class FleetOpsAgent:
    runtime: AgentRuntime
    tools: ToolRuntime
    workflow: WorkflowDefinition[FleetOpsAgentState]
    tool_names: tuple[str, ...]
    run_audit: RunAuditService | None = None
    assembler: FleetOpsContextAssembler | None = None
    session_store: SessionStore | None = None

    @classmethod
    def create(
        cls,
        runtime: AgentRuntime,
        tool_names: tuple[str, ...],
        tool_registry: ToolRegistry,
        tools: ToolRuntime,
        assembler: FleetOpsContextAssembler,
        run_audit: RunAuditService | None = None,
        session_store: SessionStore | None = None,
    ) -> FleetOpsAgent:
        names = tuple(sorted(tool_names))
        if names != tool_registry.snapshot().names:
            raise ValueError("Agent Tool names must match the frozen Registry")
        return cls(
            runtime=runtime,
            tools=tools,
            workflow=build_fleetops_workflow(
                tool_registry, names, assembler, tools, session_store
            ),
            tool_names=names,
            run_audit=run_audit,
            assembler=assembler,
            session_store=session_store,
        )

    @property
    def descriptor(self) -> AgentDescriptor:
        return AgentDescriptor(
            agent_id=AGENT_ID,
            name="FleetOps Agent",
            version=AGENT_VERSION,
            description="Governed multi-server operations assistant",
        )

    def _validate_admission(self, environment_id: str, context: RunContext) -> None:
        spec = context.spec
        descriptor = self.descriptor
        if (spec.agent_id, spec.agent_version) != (
            descriptor.agent_id,
            descriptor.version,
        ):
            raise RuntimeConfigurationError("agent snapshot does not match RunSpec")
        if environment_id != spec.environment_id:
            raise RuntimeConfigurationError(
                "request environment does not match RunSpec"
            )
        if spec.prompt_version != PROMPT_VERSION:
            raise RuntimeConfigurationError("prompt snapshot does not match Agent")
        if spec.tool_names != self.tool_names:
            raise RuntimeConfigurationError("tool snapshot does not match Agent")
        if not self.runtime.llm.capabilities.tool_calling:
            raise RuntimeConfigurationError(
                "FleetOpsAgent requires model tool-calling support"
            )

    async def run(
        self,
        request: FleetOpsRequest,
        context: RunContext,
    ) -> RunOutcome[FleetOpsAgentState]:
        self._validate_admission(request.environment_id, context)
        history = tuple(
            LLMMessage(role=LLMRole(turn.role), content=turn.content)
            for turn in request.history
        )
        initial_state = FleetOpsAgentState(
            query=request.query,
            environment_id=request.environment_id,
            workspace_root=context.workspace_root,
            messages=history
            + (LLMMessage(role=LLMRole.USER, content=request.query),),
        )
        return await self._run_state(initial_state, context)

    async def continue_turn(
        self,
        state: FleetOpsAgentState,
        user_input: str,
        context: RunContext,
    ) -> RunOutcome[FleetOpsAgentState]:
        self._validate_admission(state.environment_id, context)
        if state.awaiting_approval is not None:
            raise ValueError("natural-language messages cannot approve an action plan")
        if not user_input.strip():
            raise ValueError("user input must not be blank")
        continued = state.model_copy(
            update={
                "query": user_input,
                "messages": state.messages
                + (LLMMessage(role=LLMRole.USER, content=user_input),),
                "pending_tool_calls": (),
                "awaiting_user_input": None,
                "awaiting_plan": None,
                "final_answer": None,
                "error_code": None,
                "response": None,
            }
        )
        return await self._run_state(continued, context)

    async def resume_authorized_plan(
        self,
        state: FleetOpsAgentState,
        approval: ApprovalRecord,
        authorization: ExecutionAuthorization,
        context: RunContext,
    ) -> RunOutcome[FleetOpsAgentState]:
        """Execute a frozen plan before returning its outcome to the LLM."""

        self._validate_admission(state.environment_id, context)
        request = state.awaiting_approval
        if request is None:
            raise ValueError("state has no action plan awaiting approval")
        outcome = await self.tools.execute_authorized_plan(
            request.plan, approval, authorization, context
        )
        if self.assembler is None:
            raise RuntimeError("FleetOps context assembler is unavailable")
        model_context, truncated = self.assembler.project_tool_outcome(outcome)
        call_id = request.plan.source_call_id
        await self._persist_resumed_tool_result(context, call_id, model_context)
        messages = tuple(
            LLMMessage(
                role=LLMRole.TOOL,
                tool_call_id=call_id,
                content=model_context,
            )
            if message.role is LLMRole.TOOL and message.tool_call_id == call_id
            else message
            for message in state.messages
        )
        if not any(
            message.role is LLMRole.TOOL and message.tool_call_id == call_id
            for message in state.messages
        ):
            messages = messages + (
                LLMMessage(
                    role=LLMRole.TOOL,
                    tool_call_id=call_id,
                    content=model_context,
                ),
            )
        definition = self.tools.get_definition(request.plan.tool_name)
        frozen_call = LLMToolCall(
            id=call_id,
            name=request.plan.tool_name,
            arguments_json=json.dumps(
                request.plan.validated_arguments,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            ),
        )
        observation = enrich_observation(
            CapabilityObservation(
            call_id=call_id,
            tool_name=request.plan.tool_name,
            status=outcome.result.status,
            summary=outcome.result.summary,
            model_context=model_context,
            error=self.assembler.project_tool_error(outcome.result.error),
            evidence_refs=outcome.result.artifact_refs,
            truncated=truncated,
            ),
            frozen_call,
            outcome,
            argument_digest(frozen_call),
            effect_kind=(
                definition.effect_kind if definition else ToolEffectKind.NONE
            ),
            progress_kind=(
                definition.progress_kind if definition else ToolProgressKind.NONE
            ),
            convergence_group=(
                definition.convergence_group
                if definition
                else ToolConvergenceGroup.DEFAULT
            ),
        )
        observations = tuple(
            observation if item.call_id == call_id else item
            for item in state.capability_observations
        )
        resumed = state.model_copy(
            update={
                "messages": messages,
                "capability_observations": observations,
                "evidence_refs": tuple(
                    dict.fromkeys(state.evidence_refs + outcome.result.artifact_refs)
                ),
                "change_ledger": append_tool_result(
                    state.change_ledger,
                    call_id=call_id,
                    tool_name=request.plan.tool_name,
                    status=outcome.result.status.value,
                    summary=outcome.result.summary,
                    data=dict(outcome.result.data),
                ),
                "awaiting_approval": None,
                "final_answer": None,
                "response": None,
                "error_code": (
                    "controlled_execution_unknown"
                    if has_unknown_effect(outcome)
                    else None
                ),
            }
        )
        return await self._run_state(resumed, context)

    async def _persist_resumed_tool_result(
        self, context: RunContext, call_id: str, content: str
    ) -> None:
        if self.session_store is None or context.session_id is None:
            return
        sequence = len(
            await self.session_store.list_messages(context.session_id)
        ) + 1
        await self.session_store.append_message(
            MessageRecord(
                message_id=f"m-{uuid4().hex}",
                session_id=context.session_id,
                run_id=context.run_id,
                sequence=sequence,
                role=MessageRole.TOOL,
                kind=MessageKind.TOOL_RESULT,
                content=content,
                protocol={"tool_call_id": call_id},
                coverage_start_message_id=None,
                coverage_end_message_id=None,
                tail_start_message_id=None,
                created_at=datetime.now(timezone.utc),
            )
        )

    async def resume_task_plan(
        self,
        state: FleetOpsAgentState,
        *,
        plan_id: str,
        plan_revision: int,
        context: RunContext,
    ) -> RunOutcome[FleetOpsAgentState]:
        """Resume the exact ToolCall frozen before TaskPlan approval."""

        self._validate_admission(state.environment_id, context)
        if self.session_store is None or context.session_id is None:
            raise ValueError("TaskPlan resume requires a persistent Session")
        plan = await self.session_store.get_task_plan(
            context.session_id, plan_revision
        )
        if (
            plan is None
            or plan.plan_id != plan_id
            or plan.revision != plan_revision
            or plan.status is not TaskPlanStatus.APPROVED
        ):
            raise ValueError("approved TaskPlan could not be resolved")
        record = await self.session_store.get_task_plan_tool_call(
            context.session_id, plan_id, plan_revision
        )
        if record is None:
            raise ValueError("approved TaskPlan has no pending ToolCall")
        definition = self.tools.get_definition(record.tool_name)
        if definition is None or definition.read_only:
            raise ValueError("approved TaskPlan ToolCall is unavailable")
        frozen_call = LLMToolCall(
            id=record.source_call_id,
            name=record.tool_name,
            arguments_json=json.dumps(
                dict(record.arguments),
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            ),
        )
        resumed = state.model_copy(
            update={
                "messages": collapse_suspended_call_history(
                    state.messages, frozen_call.id
                ),
                "pending_tool_calls": (frozen_call,),
                "awaiting_plan": None,
                "approved_plan": plan,
                "capability_observations": tuple(
                    observation
                    for observation in state.capability_observations
                    if observation.error is None
                    or observation.error.code != "task_plan_revision_required"
                ),
                "final_answer": None,
                "response": None,
                "error_code": None,
            }
        )
        return await self._run_state(resumed, context)

    async def _run_state(
        self, state: FleetOpsAgentState, context: RunContext
    ) -> RunOutcome[FleetOpsAgentState]:
        outcome = await self.runtime.run_workflow(self.workflow, state, context)
        if (
            outcome.state.response is None
            and outcome.error_code in {
                "budget_exceeded",
                "deadline_insufficient",
                "model_retry_exhausted",
                "model_request_rejected",
            }
        ):
            response = project_run_termination(
                outcome.state,
                run_id=context.run_id,
                error_code=outcome.error_code,
            )
            outcome = replace(
                outcome,
                state=outcome.state.model_copy(
                    update={"response": response, "error_code": outcome.error_code}
                ),
            )
        if self.run_audit is not None:
            response = outcome.state.response
            spec = context.spec
            await self.run_audit.record(
                RunAuditContext(
                    run_id=context.run_id,
                    session_id=context.session_id,
                    session_revision=context.session_revision,
                    actor_id=context.actor_id,
                    environment_id=spec.environment_id,
                    model_id=spec.model_id,
                    agent_version=spec.agent_version,
                    workflow_id=spec.workflow_id,
                    workflow_version=spec.workflow_version,
                    prompt_version=spec.prompt_version,
                    policy_version=spec.policy_version,
                ),
                evidence_refs=outcome.state.evidence_refs,
                status=outcome.status.value,
                response_status=response.status.value if response else None,
                error_code=outcome.error_code
                or (response.error_code if response else None),
            )
        return outcome
