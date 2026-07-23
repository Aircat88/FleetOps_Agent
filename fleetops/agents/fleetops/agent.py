"""Stateless FleetOpsAgent product facade."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from fleetops.agent_runtime.agent import AgentDescriptor
from fleetops.agent_runtime.run_context import RunContext
from fleetops.agent_runtime.runtime import AgentRuntime
from fleetops.agent_runtime.tools.types import ToolDefinition
from fleetops.agent_runtime.workflow.definition import WorkflowDefinition
from fleetops.agent_runtime.workflow.types import RunOutcome, RuntimeConfigurationError
from fleetops.agents.fleetops.context import FleetOpsContextAssembler
from fleetops.agents.fleetops.prompts import PROMPT_VERSION
from fleetops.agents.fleetops.schemas import FleetOpsRequest
from fleetops.agents.fleetops.state import FleetOpsAgentState
from fleetops.agents.fleetops.workflow import build_fleetops_workflow
from fleetops.application.services.run_audit import RunAuditService
from fleetops.llm.types import LLMMessage, LLMRole

AGENT_ID = "fleetops"
AGENT_VERSION = "2.0.0"


@dataclass(frozen=True, slots=True)
class FleetOpsAgent:
    runtime: AgentRuntime
    workflow: WorkflowDefinition[FleetOpsAgentState]
    tool_names: tuple[str, ...]
    run_audit: RunAuditService | None = None

    @classmethod
    def create(
        cls,
        runtime: AgentRuntime,
        tool_definitions: Iterable[ToolDefinition],
        assembler: FleetOpsContextAssembler,
        run_audit: RunAuditService | None = None,
    ) -> FleetOpsAgent:
        definitions = tuple(sorted(tool_definitions, key=lambda item: item.name))
        names = tuple(item.name for item in definitions)
        if len(set(names)) != len(names):
            raise ValueError("FleetOpsAgent tool definitions must be unique")
        specs = tuple(item.to_llm_spec() for item in definitions)
        return cls(
            runtime=runtime,
            workflow=build_fleetops_workflow(specs, assembler),
            tool_names=names,
            run_audit=run_audit,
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
        if not user_input.strip():
            raise ValueError("user input must not be blank")
        continued = state.model_copy(
            update={
                "query": user_input,
                "messages": state.messages
                + (LLMMessage(role=LLMRole.USER, content=user_input),),
                "pending_capability_calls": (),
                "executed_call_keys": (),
                "awaiting_user_input": None,
                "final_answer": None,
                "error_code": None,
                "response": None,
            }
        )
        return await self._run_state(continued, context)

    async def _run_state(
        self, state: FleetOpsAgentState, context: RunContext
    ) -> RunOutcome[FleetOpsAgentState]:
        outcome = await self.runtime.run_workflow(self.workflow, state, context)
        if self.run_audit is not None:
            response = outcome.state.response
            await self.run_audit.record(
                context,
                evidence_refs=outcome.state.evidence_refs,
                status=outcome.status.value,
                response_status=response.status.value if response else None,
                error_code=outcome.error_code
                or (response.error_code if response else None),
            )
        return outcome
