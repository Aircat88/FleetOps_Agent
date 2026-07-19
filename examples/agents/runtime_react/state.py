"""Immutable per-run state for the Runtime ReAct example."""

from pydantic import BaseModel, ConfigDict

from examples.agents.runtime_react.schemas import ReactChatResponse, ToolObservation
from fleetops.llm.types import LLMMessage, LLMToolCall


class RuntimeReActState(BaseModel):
    model_config = ConfigDict(frozen=True)

    query: str
    environment_id: str
    messages: tuple[LLMMessage, ...]
    pending_tool_calls: tuple[LLMToolCall, ...] = ()
    tool_observations: tuple[ToolObservation, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    final_answer: str | None = None
    error_code: str | None = None
    response: ReactChatResponse | None = None

