"""Stateless FleetOpsAgent product facade."""

from __future__ import annotations

from dataclasses import dataclass

from fleetops.agent_runtime.agent import AgentDescriptor
from fleetops.agent_runtime.run_context import RunContext
from fleetops.agent_runtime.runtime import AgentRuntime
from fleetops.agent_runtime.workflow.definition import WorkflowDefinition
from fleetops.agent_runtime.workflow.types import (
    RunOutcome,
    RuntimeConfigurationError,
)
from fleetops.agents.fleetops.schemas import FleetOpsRequest
from fleetops.agents.fleetops.state import FleetOpsAgentState
from fleetops.agents.fleetops.workflow import (
    build_diagnosis_workflow,
    build_phase1_diagnosis_workflow,
)
from fleetops.application.services.diagnosis_audit import DiagnosisAuditService

AGENT_ID = "fleetops"
AGENT_VERSION = "phase0-v1"
PHASE1_AGENT_VERSION = "phase1-v1"


@dataclass(frozen=True, slots=True)
class FleetOpsAgent:
    runtime: AgentRuntime
    workflow: WorkflowDefinition[FleetOpsAgentState]
    diagnosis_audit: DiagnosisAuditService | None = None
    version: str = AGENT_VERSION

    @classmethod
    def create(
        cls,
        runtime: AgentRuntime,
        diagnosis_audit: DiagnosisAuditService | None = None,
    ) -> FleetOpsAgent:
        return cls(
            runtime=runtime,
            workflow=build_diagnosis_workflow(),
            diagnosis_audit=diagnosis_audit,
            version=AGENT_VERSION,
        )

    @classmethod
    def create_phase1(
        cls,
        runtime: AgentRuntime,
        inventory,
        context_assembler,
        diagnosis_audit: DiagnosisAuditService,
    ) -> FleetOpsAgent:
        return cls(
            runtime=runtime,
            workflow=build_phase1_diagnosis_workflow(inventory, context_assembler),
            diagnosis_audit=diagnosis_audit,
            version=PHASE1_AGENT_VERSION,
        )

    @property
    def descriptor(self) -> AgentDescriptor:
        return AgentDescriptor(
            agent_id=AGENT_ID,
            name="FleetOps Agent",
            version=self.version,
            description="Evidence-driven multi-host operations diagnostic assistant",
        )

    async def run(
        self,
        request: FleetOpsRequest,
        context: RunContext,
    ) -> RunOutcome[FleetOpsAgentState]:
        descriptor = self.descriptor
        if (context.spec.agent_id, context.spec.agent_version) != (
            descriptor.agent_id,
            descriptor.version,
        ):
            raise RuntimeConfigurationError("agent snapshot does not match RunSpec")
        if request.environment_id != context.spec.environment_id:
            raise RuntimeConfigurationError("request environment does not match RunSpec")
        initial_state = FleetOpsAgentState(
            query=request.query,
            environment_id=request.environment_id,
        )
        outcome = await self.runtime.run_workflow(
            self.workflow, initial_state, context
        )
        if self.diagnosis_audit is not None:
            await self.diagnosis_audit.record(
                context,
                target_ids=outcome.state.target_ids,
                evidence_refs=outcome.state.evidence_refs,
                status=outcome.status.value,
                error_code=outcome.error_code,
            )
        return outcome
