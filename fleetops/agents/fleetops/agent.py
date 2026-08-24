"""Stateless FleetOpsAgent facade over the single product AgentLoop."""

from __future__ import annotations

from dataclasses import dataclass

from fleetops.agent_runtime.agent import AgentDescriptor
from fleetops.agent_runtime.run_context import RunContext
from fleetops.agent_runtime.runtime import AgentRuntime
from fleetops.agent_runtime.outcome import RunOutcome, RuntimeConfigurationError
from fleetops.agents.fleetops.agent_loop import AgentLoop
from fleetops.agents.fleetops.context import FleetOpsContextAssembler
from fleetops.agents.fleetops.prompts import PROMPT_VERSION
from fleetops.agents.fleetops.schemas import FleetOpsRequest
from fleetops.agents.fleetops.session_store import SessionStore
from fleetops.agents.fleetops.state import FleetOpsAgentState
from fleetops.application.services.interaction_service import InteractionRequest
from fleetops.application.services.run_audit import RunAuditContext, RunAuditService
from fleetops.application.services.skill_service import SkillService
from fleetops.llm.types import LLMMessage, LLMRole
from fleetops.tools.core.registry import ToolRegistry
from fleetops.tools.core.runtime import ToolRuntime


AGENT_ID = "fleetops"
AGENT_VERSION = "6.0.0"


@dataclass(frozen=True, slots=True)
class FleetOpsAgent:
    runtime: AgentRuntime
    tools: ToolRuntime
    loop: AgentLoop
    tool_names: tuple[str, ...]
    run_audit: RunAuditService | None = None
    session_store: SessionStore | None = None

    @classmethod
    def create(
        cls, runtime: AgentRuntime, tool_names: tuple[str, ...],
        tool_registry: ToolRegistry, tools: ToolRuntime,
        assembler: FleetOpsContextAssembler,
        run_audit: RunAuditService | None = None,
        session_store: SessionStore | None = None,
        skills: SkillService | None = None,
    ) -> "FleetOpsAgent":
        names = tuple(sorted(tool_names))
        if names != tool_registry.snapshot().names:
            raise ValueError("Agent Tool names must match the frozen Registry")
        loop = AgentLoop(runtime, tools, tool_registry, names, assembler, session_store, skills)
        return cls(runtime, tools, loop, names, run_audit, session_store)

    @property
    def descriptor(self) -> AgentDescriptor:
        return AgentDescriptor(
            agent_id=AGENT_ID, name="FleetOps Agent", version=AGENT_VERSION,
            description="Governed general reasoning and execution agent",
        )

    def _validate_admission(self, environment_id: str, context: RunContext) -> None:
        descriptor = self.descriptor
        spec = context.spec
        if (spec.agent_id, spec.agent_version) != (descriptor.agent_id, descriptor.version):
            raise RuntimeConfigurationError("agent snapshot does not match RunSpec")
        if environment_id != spec.environment_id:
            raise RuntimeConfigurationError("request environment does not match RunSpec")
        if (
            spec.prompt_version != PROMPT_VERSION
            or spec.tool_names != self.tool_names
            or tuple(item.as_dict() for item in spec.tool_snapshot)
            != tuple(item.as_dict() for item in self.loop.registry.snapshot().contracts)
        ):
            raise RuntimeConfigurationError("prompt or Tool snapshot does not match Agent")
        if not self.runtime.llm_for(spec.model_id).capabilities.tool_calling:
            raise RuntimeConfigurationError("FleetOpsAgent requires Tool Calling support")

    async def run(
        self, request: FleetOpsRequest, context: RunContext
    ) -> RunOutcome[FleetOpsAgentState]:
        self._validate_admission(request.environment_id, context)
        messages = tuple(
            LLMMessage(role=LLMRole(item.role), content=item.content)
            for item in request.history
        ) + (LLMMessage(role=LLMRole.USER, content=request.query),)
        state = FleetOpsAgentState(
            query=request.query, environment_id=request.environment_id,
            workspace_root=context.workspace_root, messages=messages,
        )
        return await self._run_state(state, context)

    async def continue_turn(
        self, state: FleetOpsAgentState, user_input: str, context: RunContext
    ) -> RunOutcome[FleetOpsAgentState]:
        self._validate_admission(state.environment_id, context)
        if not user_input.strip():
            raise ValueError("user input must not be blank")
        continued = state.model_copy(update={
            "query": user_input,
            "messages": state.messages + (LLMMessage(role=LLMRole.USER, content=user_input),),
            "pending_tool_calls": (), "awaiting_interaction": None,
            "error_code": None, "response": None,
        })
        return await self._run_state(continued, context)

    async def resume_interaction(
        self, state: FleetOpsAgentState, request: InteractionRequest,
        context: RunContext,
    ) -> RunOutcome[FleetOpsAgentState]:
        self._validate_admission(state.environment_id, context)
        outcome = await self.tools.resume_interaction(request, context)
        model_context, truncated = self.loop.assembler.project_tool_outcome(outcome)
        assert request.source_call_id is not None
        calls = (
            await self.session_store.list_tool_calls(request.session_id)
            if self.session_store is not None else ()
        )
        call_name = next(
            (item.tool_name for item in calls
             if item.source_call_id == request.source_call_id),
            "interaction",
        )
        observation = __import__(
            "fleetops.agents.fleetops.schemas", fromlist=["CapabilityObservation"]
        ).CapabilityObservation(
            call_id=request.source_call_id, tool_name=call_name,
            status=outcome.result.status, summary=outcome.result.summary,
            model_context=model_context,
            error=self.loop.assembler.project_tool_error(outcome.result.error),
            evidence_refs=outcome.result.artifact_refs, truncated=truncated,
        )
        await self.loop._persist_tool_result(
            request.source_call_id, model_context, context
        )
        resumed = state.model_copy(update={
            "messages": state.messages + (LLMMessage(
                role=LLMRole.TOOL, tool_call_id=request.source_call_id,
                content=model_context,
            ),),
            "capability_observations": state.capability_observations + (observation,),
            "awaiting_interaction": None, "response": None, "error_code": None,
        })
        return await self._run_state(resumed, context)

    async def compact_history(
        self, state: FleetOpsAgentState, context: RunContext
    ) -> bool:
        """Persist a structured summary without creating a conversational turn."""

        self._validate_admission(state.environment_id, context)
        context_window = self.runtime.llm_for(
            context.spec.model_id
        ).capabilities.context_window_tokens
        compacted, _ = await self.loop._compact(state, context, context_window)
        if compacted is None:
            return False
        if compacted.created:
            await self.loop._persist_compaction(compacted, context)
        return compacted.created

    async def _run_state(
        self, state: FleetOpsAgentState, context: RunContext
    ) -> RunOutcome[FleetOpsAgentState]:
        outcome = await self.loop.run(state, context)
        if self.run_audit is not None:
            response = outcome.state.response
            spec = context.spec
            await self.run_audit.record(
                RunAuditContext(
                    run_id=context.run_id,
                    session_id=context.session_id,
                    session_revision=context.session_revision,
                    project_id=(context.project_access.project_id if context.project_access else None),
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
                error_code=(
                    outcome.error_code
                    or outcome.state.error_code
                    or (response.error_code if response else None)
                ),
            )
        return outcome
