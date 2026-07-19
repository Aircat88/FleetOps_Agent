"""A Runtime-driven ReAct teaching example.

This package is not a FleetOps product Agent.  It demonstrates how to compose the
existing WorkflowRunner, NodeContext, LLM contracts, and ToolGateway without
introducing a second control loop.
"""

from examples.agents.runtime_react.agent import RuntimeReActAgent
from examples.agents.runtime_react.schemas import (
    ChatTurn,
    ReactChatRequest,
    ReactChatResponse,
    ToolObservation,
)

__all__ = [
    "ChatTurn",
    "ReactChatRequest",
    "ReactChatResponse",
    "RuntimeReActAgent",
    "ToolObservation",
]

