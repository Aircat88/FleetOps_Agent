"""Frozen Phase 0 FleetOps diagnosis workflow."""

from fleetops.agent_runtime.workflow.definition import WorkflowDefinition
from fleetops.agent_runtime.workflow.types import END
from fleetops.agents.fleetops.nodes import (
    CollectNode,
    DiagnoseNode,
    ReportNode,
    ScopeNode,
)
from fleetops.agents.fleetops.state import FleetOpsAgentState

WORKFLOW_ID = "fleetops.diagnosis"
WORKFLOW_VERSION = "phase0-v1"
PHASE1_WORKFLOW_VERSION = "phase1-v1"


def build_diagnosis_workflow() -> WorkflowDefinition[FleetOpsAgentState]:
    return WorkflowDefinition(
        workflow_id=WORKFLOW_ID,
        version=WORKFLOW_VERSION,
        entry_node="scope",
        nodes={
            "scope": ScopeNode(),
            "collect": CollectNode(),
            "diagnose": DiagnoseNode(),
            "report": ReportNode(),
        },
        routes={
            ("scope", "scoped"): "collect",
            ("scope", "invalid_scope"): "report",
            ("collect", "collected"): "diagnose",
            ("collect", "collection_failed"): "report",
            ("diagnose", "diagnosed"): "report",
            ("diagnose", "insufficient_evidence"): "report",
            ("diagnose", "invalid_model_output"): "report",
            ("report", "done"): END,
        },
    )


def build_phase1_diagnosis_workflow(
    inventory,
    context_assembler,
) -> WorkflowDefinition[FleetOpsAgentState]:
    from fleetops.agents.fleetops.nodes import ReportNode
    from fleetops.agents.fleetops.phase1_nodes import (
        Phase1CollectNode,
        Phase1DiagnoseNode,
        Phase1ScopeNode,
    )

    return WorkflowDefinition(
        workflow_id=WORKFLOW_ID,
        version=PHASE1_WORKFLOW_VERSION,
        entry_node="scope",
        nodes={
            "scope": Phase1ScopeNode(inventory),
            "collect": Phase1CollectNode(inventory),
            "diagnose": Phase1DiagnoseNode(context_assembler),
            "report": ReportNode(),
        },
        routes={
            ("scope", "scoped"): "collect",
            ("scope", "invalid_scope"): "report",
            ("collect", "collected"): "diagnose",
            ("collect", "collection_failed"): "report",
            ("collect", "no_new_evidence"): "report",
            ("diagnose", "needs_more_evidence"): "collect",
            ("diagnose", "diagnosed"): "report",
            ("diagnose", "explicit_unknown"): "report",
            ("diagnose", "insufficient_evidence"): "report",
            ("diagnose", "invalid_model_output"): "report",
            ("report", "done"): END,
        },
    )
