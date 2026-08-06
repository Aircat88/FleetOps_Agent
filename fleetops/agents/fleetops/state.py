"""Immutable per-session FleetOps product state."""

from pydantic import BaseModel, ConfigDict, Field

from fleetops.agents.fleetops.schemas import (
    CapabilityObservation,
    FleetOpsResponse,
    UserInputRequest,
)
from fleetops.llm.types import LLMMessage, LLMToolCall
from fleetops.application.services.action_plan_service import ApprovalRequest
from fleetops.tools.core.types import (
    ToolConvergenceGroup,
    ToolEffectKind,
    ToolErrorCategory,
    ToolProgressKind,
    ToolStatus,
)


class ToolAttemptRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    call_id: str = Field(min_length=1)
    tool_name: str = Field(min_length=1)
    effect_kind: ToolEffectKind = ToolEffectKind.NONE
    progress_kind: ToolProgressKind = ToolProgressKind.NONE
    convergence_group: ToolConvergenceGroup = ToolConvergenceGroup.DEFAULT
    argument_digest: str = Field(min_length=64, max_length=64)
    status: ToolStatus
    error_category: ToolErrorCategory | None = None
    error_code: str | None = None
    issue_codes: tuple[str, ...] = ()
    failure_fingerprint: str | None = Field(default=None, min_length=64, max_length=64)


class FleetOpsAgentState(BaseModel):
    model_config = ConfigDict(frozen=True)

    query: str
    environment_id: str
    messages: tuple[LLMMessage, ...]
    pending_tool_calls: tuple[LLMToolCall, ...] = ()
    capability_observations: tuple[CapabilityObservation, ...] = ()
    tool_attempts: tuple[ToolAttemptRecord, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    awaiting_user_input: UserInputRequest | None = None
    awaiting_approval: ApprovalRequest | None = None
    final_answer: str | None = None
    error_code: str | None = None
    response: FleetOpsResponse | None = None
    workspace_root: str | None = None
