"""Immutable per-session FleetOps product state."""

from pydantic import BaseModel, ConfigDict

from fleetops.agents.fleetops.plan import TaskPlan
from fleetops.agents.fleetops.schemas import (
    CapabilityObservation,
    FleetOpsResponse,
    UserInputRequest,
)
from fleetops.application.services.action_plan_service import ApprovalRequest
from fleetops.application.services.change_ledger import ChangeLedger
from fleetops.llm.types import LLMMessage, LLMToolCall

class FleetOpsAgentState(BaseModel):
    model_config = ConfigDict(frozen=True)

    query: str
    environment_id: str
    messages: tuple[LLMMessage, ...]
    pending_tool_calls: tuple[LLMToolCall, ...] = ()
    capability_observations: tuple[CapabilityObservation, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    change_ledger: ChangeLedger = ChangeLedger()
    awaiting_user_input: UserInputRequest | None = None
    awaiting_approval: ApprovalRequest | None = None
    awaiting_plan: TaskPlan | None = None
    approved_plan: TaskPlan | None = None
    final_answer: str | None = None
    error_code: str | None = None
    response: FleetOpsResponse | None = None
    workspace_root: str | None = None
