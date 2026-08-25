"""Immutable per-session FleetOps product state."""

from pydantic import BaseModel, ConfigDict

from fleetops.agents.fleetops.schemas import CapabilityObservation, FleetOpsResponse
from fleetops.application.services.interaction_service import InteractionRequest
from fleetops.application.services.change_ledger import ChangeLedger
from fleetops.llm.types import LLMMessage, LLMToolCall

class FleetOpsAgentState(BaseModel):
    model_config = ConfigDict(frozen=True)

    query: str
    environment_id: str
    messages: tuple[LLMMessage, ...]
    memory_source_ids: tuple[str, ...] = ()
    pending_tool_calls: tuple[LLMToolCall, ...] = ()
    capability_observations: tuple[CapabilityObservation, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    change_ledger: ChangeLedger = ChangeLedger()
    awaiting_interaction: InteractionRequest | None = None
    error_code: str | None = None
    response: FleetOpsResponse | None = None
    workspace_root: str | None = None
