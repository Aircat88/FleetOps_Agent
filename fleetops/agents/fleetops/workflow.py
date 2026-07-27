"""The single governed FleetOps product workflow."""

from fleetops.agent_runtime.workflow.definition import WorkflowDefinition
from fleetops.agent_runtime.workflow.types import END
from fleetops.agents.fleetops.context import FleetOpsContextAssembler
from fleetops.agents.fleetops.nodes import (
    AwaitUserInputNode,
    AwaitApprovalNode,
    InvokeToolNode,
    ReasonNode,
    RespondNode,
)
from fleetops.agents.fleetops.state import FleetOpsAgentState
from fleetops.tools.core.registry import ToolRegistry

WORKFLOW_ID = "fleetops.main"
WORKFLOW_VERSION = "4.0.0"


def build_fleetops_workflow(
    tool_registry: ToolRegistry,
    tool_names: tuple[str, ...],
    assembler: FleetOpsContextAssembler,
) -> WorkflowDefinition[FleetOpsAgentState]:
    return WorkflowDefinition(
        workflow_id=WORKFLOW_ID,
        version=WORKFLOW_VERSION,
        entry_node="reason",
        nodes={
            "reason": ReasonNode(tool_registry, tool_names, assembler),
            "invoke_tool": InvokeToolNode(tool_registry, assembler),
            "await_user_input": AwaitUserInputNode(),
            "await_approval": AwaitApprovalNode(),
            "respond": RespondNode(),
        },
        routes={
            ("reason", "final_answer"): "respond",
            ("reason", "tool_calls"): "invoke_tool",
            ("reason", "invalid_response"): "respond",
            ("invoke_tool", "observed"): "reason",
            ("invoke_tool", "await_user_input"): "await_user_input",
            ("invoke_tool", "await_approval"): "await_approval",
            ("invoke_tool", "terminated"): "respond",
            ("invoke_tool", "stalled"): "respond",
            ("await_user_input", "done"): END,
            ("await_approval", "done"): END,
            ("respond", "done"): END,
        },
    )
