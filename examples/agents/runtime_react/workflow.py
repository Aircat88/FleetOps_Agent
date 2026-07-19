"""Explicit ReAct workflow; WorkflowRunner remains the only control loop."""

from fleetops.agent_runtime.workflow.definition import WorkflowDefinition
from fleetops.agent_runtime.workflow.types import END
from fleetops.llm.types import LLMToolSpec

from examples.agents.runtime_react.nodes import ActNode, FinalizeNode, ReasonNode
from examples.agents.runtime_react.state import RuntimeReActState

WORKFLOW_ID = "example.runtime-react"
WORKFLOW_VERSION = "v1"


def build_runtime_react_workflow(
    tool_specs: tuple[LLMToolSpec, ...],
) -> WorkflowDefinition[RuntimeReActState]:
    return WorkflowDefinition(
        workflow_id=WORKFLOW_ID,
        version=WORKFLOW_VERSION,
        entry_node="reason",
        nodes={
            "reason": ReasonNode(tool_specs),
            "act": ActNode(),
            "finalize": FinalizeNode(),
        },
        routes={
            ("reason", "actions"): "act",
            ("reason", "answered"): "finalize",
            ("reason", "invalid_response"): "finalize",
            ("act", "more_actions"): "act",
            ("act", "observed"): "reason",
            ("finalize", "done"): END,
        },
    )

