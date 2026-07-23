"""Immutable per-session FleetOps product state."""

from pydantic import BaseModel, ConfigDict

from fleetops.agents.fleetops.schemas import (
    CapabilityObservation,
    FleetOpsResponse,
    UserInputRequest,
)
from fleetops.llm.types import LLMMessage, LLMToolCall


class FleetOpsAgentState(BaseModel):
    model_config = ConfigDict(frozen=True)

    query: str
    environment_id: str
    messages: tuple[LLMMessage, ...]
    pending_capability_calls: tuple[LLMToolCall, ...] = ()
    capability_observations: tuple[CapabilityObservation, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    executed_call_keys: tuple[str, ...] = ()
    awaiting_user_input: UserInputRequest | None = None
    final_answer: str | None = None
    error_code: str | None = None
    response: FleetOpsResponse | None = None
