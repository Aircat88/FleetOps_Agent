"""The single governed FleetOps product workflow."""

from fleetops.agent_runtime.workflow.definition import WorkflowDefinition
from fleetops.agent_runtime.workflow.types import END
from fleetops.agents.fleetops.context import FleetOpsContextAssembler
from fleetops.agents.fleetops.nodes import (
    AwaitUserInputNode,
    InvokeCapabilityNode,
    ReasonNode,
    RespondNode,
)
from fleetops.agents.fleetops.state import FleetOpsAgentState
from fleetops.llm.types import LLMToolSpec

WORKFLOW_ID = "fleetops.main"
WORKFLOW_VERSION = "1.0.0"


def build_fleetops_workflow(
    capability_specs: tuple[LLMToolSpec, ...],
    assembler: FleetOpsContextAssembler,
) -> WorkflowDefinition[FleetOpsAgentState]:
    return WorkflowDefinition(
        workflow_id=WORKFLOW_ID,
        version=WORKFLOW_VERSION,
        entry_node="reason",
        nodes={
            "reason": ReasonNode(capability_specs),
            "invoke_capability": InvokeCapabilityNode(assembler),
            "await_user_input": AwaitUserInputNode(),
            "respond": RespondNode(),
        },
        routes={
            ("reason", "final_answer"): "respond",
            ("reason", "request_user_input"): "await_user_input",
            ("reason", "capability_calls"): "invoke_capability",
            ("reason", "invalid_response"): "respond",
            ("invoke_capability", "more_calls"): "invoke_capability",
            ("invoke_capability", "observed"): "reason",
            ("await_user_input", "done"): END,
            ("respond", "done"): END,
        },
    )
