"""Frozen Batch 0 contract draft; production adoption starts in Batch 1.

These models intentionally live under tests.  They make field ownership and
model-visible boundaries executable without introducing a second production
runtime during the Batch 0 architecture freeze.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, JsonValue


class FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ReplaySemantics(StrEnum):
    REPLAY_SAFE = "replay_safe"
    IDEMPOTENT_BY_KEY = "idempotent_by_key"
    NON_REPLAYABLE = "non_replayable"


class DispatchPhase(StrEnum):
    NOT_CLAIMED = "not_claimed"
    CLAIMED = "claimed"
    ADAPTER_STARTED = "adapter_started"
    RECEIPT_COMMITTED = "receipt_committed"


class ToolCallStatus(StrEnum):
    PROPOSED = "proposed"
    PREPARING = "preparing"
    AWAITING_INTERACTION = "awaiting_interaction"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"
    DENIED = "denied"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    UNKNOWN = "unknown"


class LoopControl(StrEnum):
    CONTINUE = "continue"
    SUSPEND = "suspend"
    STOP = "stop"


class EffectDescriptor(FrozenModel):
    effect_class: str = Field(min_length=1)
    external_side_effect: bool
    reversible: bool


class ActionPreview(FrozenModel):
    kind: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    details: Mapping[str, JsonValue]


class PolicySnapshot(FrozenModel):
    policy_version: str = Field(min_length=1)
    config_revision: int = Field(ge=1)
    session_scope_revision: int = Field(ge=1)
    capability_clauses: tuple[Mapping[str, JsonValue], ...]
    rule_set_refs: tuple[str, ...]


class VerificationContract(FrozenModel):
    contract_id: str = Field(min_length=1)
    required: bool
    owner: Literal["tool", "model"]
    method: str = Field(min_length=1)
    target_refs: tuple[str, ...]
    success_criteria: Mapping[str, JsonValue]
    unavailable_policy: Literal["disclose", "block"]


class PreparedAction(FrozenModel):
    action_id: str = Field(min_length=1)
    action_version: str = Field(min_length=1)
    created_at: datetime
    expires_at: datetime
    actor_id: str = Field(min_length=1)
    session_id: str = Field(min_length=1)
    session_scope_revision: int = Field(ge=1)
    config_revision: int = Field(ge=1)
    environment_id: str = Field(min_length=1)
    root_user_message_id: str = Field(min_length=1)
    source_run_id: str = Field(min_length=1)
    source_call_id: str = Field(min_length=1)
    requested_by: Literal["model", "user", "runtime"]
    tool_name: str = Field(min_length=1)
    tool_version: str = Field(min_length=1)
    tool_schema_hash: str = Field(min_length=64, max_length=64)
    parser_id: str | None
    parser_version: str | None
    executor_version: str = Field(min_length=1)
    adapter_version: str | None
    normalized_arguments: Mapping[str, JsonValue]
    resolved_targets: tuple[str, ...]
    workspace_root: str | None
    identity_refs: tuple[str, ...]
    inventory_snapshot_id: str | None
    execution_snapshot: Mapping[str, JsonValue]
    effect: EffectDescriptor
    preview: ActionPreview
    verification_contract: VerificationContract
    replay_semantics: ReplaySemantics
    idempotency_key: str | None
    policy_snapshot: PolicySnapshot
    action_hash: str = Field(min_length=64, max_length=64)


class GovernanceDecision(FrozenModel):
    decision_id: str = Field(min_length=1)
    prepared_action_id: str = Field(min_length=1)
    prepared_action_hash: str = Field(min_length=64, max_length=64)
    disposition: Literal["allow", "ask", "deny"]
    reason_code: str = Field(min_length=1)
    matched_rule_ids: tuple[str, ...]
    authorization_source: Literal["policy", "once", "session_grant", "full_auto"]
    evaluated_at: datetime


class InteractionIntent(FrozenModel):
    kind: Literal["user_input", "scope_expansion"]
    prompt: str = Field(min_length=1)
    choices: tuple[Mapping[str, JsonValue], ...] = ()
    response_schema: Mapping[str, JsonValue]
    model_projection_fields: tuple[str, ...]


class InteractionKind(StrEnum):
    USER_INPUT = "user_input"
    APPROVAL = "approval"
    SCOPE_EXPANSION = "scope_expansion"


class InteractionStatus(StrEnum):
    PENDING = "pending"
    ANSWERED = "answered"
    APPROVED = "approved"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class InteractionRequest(FrozenModel):
    interaction_id: str = Field(min_length=1)
    interaction_version: str = Field(min_length=1)
    kind: InteractionKind
    status: InteractionStatus
    session_id: str = Field(min_length=1)
    root_user_message_id: str = Field(min_length=1)
    source_run_id: str = Field(min_length=1)
    source_call_id: str | None
    prepared_action_id: str | None
    prepared_action_hash: str | None
    requested_actor_id: str = Field(min_length=1)
    response_schema: Mapping[str, JsonValue]
    safe_payload: Mapping[str, JsonValue]
    created_at: datetime
    expires_at: datetime | None
    decided_at: datetime | None
    decided_by: str | None
    response: Mapping[str, JsonValue] | None
    record_revision: int = Field(ge=1)


class RepairOwner(StrEnum):
    RUNTIME = "runtime"
    MODEL = "model"
    USER = "user"
    NONE = "none"


class RetryPolicy(StrEnum):
    AFTER_INPUT_CHANGE = "after_input_change"
    AFTER_FACT_CHANGE = "after_fact_change"
    AFTER_USER_ACTION = "after_user_action"
    RUNTIME_BOUNDED = "runtime_bounded"
    NEVER = "never"


class ToolFailure(FrozenModel):
    code: str = Field(min_length=1)
    category: str = Field(min_length=1)
    safe_message: str = Field(min_length=1)
    failed_precondition: str = Field(min_length=1)
    repair_owner: RepairOwner
    retry_policy: RetryPolicy
    required_change: str = Field(min_length=1)
    fact_ref: str | None
    observed_version: str | None
    correlation_id: str | None


class RuntimeFailure(FrozenModel):
    code: str = Field(min_length=1)
    safe_message: str = Field(min_length=1)
    correlation_id: str = Field(min_length=1)
    stage: str = Field(min_length=1)
    source_call_id: str | None
    effect_state: Literal["not_started", "known", "unknown"]


class VerificationDisposition(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    UNAVAILABLE = "unavailable"


class VerificationFact(FrozenModel):
    fact_id: str = Field(min_length=1)
    contract_id: str = Field(min_length=1)
    prepared_action_id: str = Field(min_length=1)
    prepared_action_hash: str = Field(min_length=64, max_length=64)
    source_call_id: str = Field(min_length=1)
    disposition: VerificationDisposition
    observed_at: datetime
    evidence_refs: tuple[str, ...]
    safe_summary: str = Field(min_length=1)


class CompletionOutcome(StrEnum):
    SUCCESS = "success"
    PARTIAL = "partial"
    BLOCKED = "blocked"
    INFORMATIONAL = "informational"


class CompletionProposal(FrozenModel):
    outcome: CompletionOutcome
    answer: str = Field(min_length=1)
    claimed_action_ids: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    unknown_action_ids: tuple[str, ...] = ()
    unavailable_verification_ids: tuple[str, ...] = ()


class TaskRecordStepInput(FrozenModel):
    local_ref: str = Field(min_length=1)
    title: str = Field(min_length=1)
    status: Literal["pending", "in_progress", "completed", "blocked"]
    verification_intent: str = Field(min_length=1)


class UpdateTaskRecordInput(FrozenModel):
    goal: str = Field(min_length=1)
    steps: tuple[TaskRecordStepInput, ...] = Field(min_length=1)


class PersistedTaskRecord(FrozenModel):
    task_record_id: str = Field(min_length=1)
    session_id: str = Field(min_length=1)
    root_user_message_id: str = Field(min_length=1)
    revision: int = Field(ge=1)
    created_at: datetime
    updated_at: datetime
    content: UpdateTaskRecordInput


class PreparedOperation(FrozenModel):
    normalized_arguments: Mapping[str, JsonValue]
    resolved_targets: tuple[str, ...]
    effect: EffectDescriptor
    preview: ActionPreview
    replay_semantics: ReplaySemantics
    verification_contract: VerificationContract | None


class ToolContext(FrozenModel):
    actor_id: str
    session_id: str
    root_user_message_id: str
    source_run_id: str
    source_call_id: str


class ExecutionContext(ToolContext):
    dispatch_token: str


class ReconcileContext(ToolContext):
    correlation_id: str


class ToolExecutionResult(FrozenModel):
    status: Literal["succeeded", "partial", "failed"]
    data: Mapping[str, JsonValue]


class ReconcileResult(FrozenModel):
    effect_state: Literal["known", "unknown"]
    result: ToolExecutionResult | None


VerificationFactory = Callable[[BaseModel, ToolContext], VerificationContract]


class ToolDefinitionDraft(FrozenModel):
    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    name: str
    input_model: type[BaseModel]
    read_only: bool
    concurrency_safe: bool
    may_suspend: bool
    verification_factory: VerificationFactory | None


class Phase6Tool(Protocol):
    definition: ToolDefinitionDraft

    async def prepare(
        self, semantic_input: BaseModel, context: ToolContext
    ) -> PreparedOperation | InteractionIntent: ...

    async def execute(
        self, operation: PreparedOperation, context: ExecutionContext
    ) -> ToolExecutionResult: ...

    async def reconcile(
        self, operation: PreparedOperation, context: ReconcileContext
    ) -> ReconcileResult: ...


ToolFactory = Callable[[], Awaitable[Phase6Tool] | Phase6Tool]


MODEL_VISIBLE_INPUTS = (InteractionIntent, UpdateTaskRecordInput)
RUNTIME_OWNED_MODELS = (
    PreparedAction,
    GovernanceDecision,
    InteractionRequest,
    PersistedTaskRecord,
    RuntimeFailure,
    VerificationFact,
)


def model_field_names(model: type[BaseModel]) -> frozenset[str]:
    return frozenset(model.model_fields)


def callable_name(value: Callable[..., Any]) -> str:
    return getattr(value, "__name__", value.__class__.__name__)
