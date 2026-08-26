"""Authoritative contracts shared by every FleetOps Tool."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
import re
import hashlib
import json
from typing import Any, Callable, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from fleetops.agent_runtime.events import JSONValue
from fleetops.agent_runtime.events import EventEmitter
from fleetops.agent_runtime.run_context import CancellationToken
from fleetops.llm.types import LLMToolSpec
from fleetops.application.ports.policy import CapabilityProtocol
from fleetops.application.ports.local_execution import FrozenLocalExecution
from fleetops.application.services.interaction_service import InteractionIntent
from fleetops.application.services.prepared_action_service import (
    ActionPreview, EffectDescriptor, ExecutionSnapshot, ReplaySemantics,
)
from fleetops.application.services.verification_service import VerificationContract
from fleetops.domain.project import ProjectAccessContext


class ToolStatus(StrEnum):
    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"
    DENIED = "denied"
    CANCELLED = "cancelled"


class ToolRisk(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class ToolTargetKind(StrEnum):
    NONE = "none"
    ENVIRONMENT = "environment"
    HOST_SET = "host_set"
    LOCATION = "location"


class SessionAuthorizationDecision(StrEnum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


class ToolErrorCategory(StrEnum):
    VALIDATION = "validation"
    PERMISSION = "permission"
    TIMEOUT = "timeout"
    TRANSPORT = "transport"
    REMOTE_EXECUTION = "remote_execution"
    LOCAL_EXECUTION = "local_execution"
    INTERNAL = "internal"
    CANCELLED = "cancelled"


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


class UserInputRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    question: str = Field(min_length=1, max_length=1000)
    missing_fields: tuple[str, ...] = ()

    @field_validator("question")
    @classmethod
    def reject_blank_question(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("question must not be blank")
        return value


@dataclass(frozen=True, slots=True)
class ToolValidationIssue:
    code: str
    path: tuple[str | int, ...]
    message: str
    correction: str | None = None

    def __post_init__(self) -> None:
        if not self.code or not self.message:
            raise ValueError("validation issue code and message must not be empty")


class ValidationErrorProjector(Protocol):
    def __call__(self, error: ValidationError) -> tuple[ToolValidationIssue, ...]: ...


@dataclass(frozen=True, slots=True)
class ToolErrorInfo:
    code: str
    category: ToolErrorCategory
    safe_message: str
    failed_precondition: str = "operation_completed_without_error"
    repair_owner: RepairOwner = RepairOwner.NONE
    retry_policy: RetryPolicy = RetryPolicy.NEVER
    required_change: str = "No retry is required."
    fact_ref: str | None = None
    observed_version: str | None = None
    correlation_id: str | None = None
    issues: tuple[ToolValidationIssue, ...] = ()
    stage: str | None = None
    batch_id: str | None = None
    step_id: str | None = None
    target_id: str | None = None

    def __post_init__(self) -> None:
        if not self.code or not self.safe_message:
            raise ValueError("tool error code and safe_message must not be empty")
        if (
            not isinstance(self.failed_precondition, str)
            or not self.failed_precondition.strip()
        ):
            raise ValueError(
                "tool error failed_precondition must be a non-empty string"
            )
        if self.category is not ToolErrorCategory.VALIDATION and self.issues:
            raise ValueError("only validation errors may contain validation issues")
        location = (self.batch_id, self.step_id, self.target_id)
        if self.stage is None and any(location):
            raise ValueError("tool error location requires a stage")
        if any(location) and not all(location):
            raise ValueError("tool error location must be complete")


ToolFailure = ToolErrorInfo


@dataclass(frozen=True, slots=True)
class ProviderFailure:
    code: str
    safe_message: str
    retry_policy: RetryPolicy
    correlation_id: str


@dataclass(frozen=True, slots=True)
class RuntimeFailure:
    code: str
    safe_message: str
    correlation_id: str
    stage: str
    source_call_id: str | None
    effect_state: Literal["not_started", "known", "unknown"]


@dataclass(frozen=True, slots=True)
class ToolTiming:
    duration_ms: int
    attempts: int = 1

    def __post_init__(self) -> None:
        if self.duration_ms < 0 or self.attempts <= 0:
            raise ValueError("invalid tool timing")


@dataclass(frozen=True, slots=True)
class TargetResult:
    target_id: str
    status: ToolStatus
    data: Mapping[str, JSONValue] = field(default_factory=dict)
    error: ToolErrorInfo | None = None

    def __post_init__(self) -> None:
        if not self.target_id:
            raise ValueError("target_id must not be empty")
        if self.status in (ToolStatus.FAILED, ToolStatus.DENIED) and self.error is None:
            raise ValueError("failed or denied target results require an error")
        if self.status is ToolStatus.SUCCESS and self.error is not None:
            raise ValueError("successful target results cannot contain an error")
        if self.status is ToolStatus.CANCELLED and (
            self.error is None or self.error.category is not ToolErrorCategory.CANCELLED
        ):
            raise ValueError("cancelled target results require a cancelled error")


@dataclass(frozen=True, slots=True)
class ToolResult:
    status: ToolStatus
    summary: str
    data: Mapping[str, JSONValue]
    error: ToolErrorInfo | None
    timing: ToolTiming
    target_results: tuple[TargetResult, ...] = ()
    artifact_refs: tuple[str, ...] = ()
    truncated: bool = False
    presentation: "ToolPresentationPayload | None" = None

    def __post_init__(self) -> None:
        if self.status in (ToolStatus.FAILED, ToolStatus.DENIED) and self.error is None:
            raise ValueError("failed or denied results require an error")
        if self.status is ToolStatus.SUCCESS and self.error is not None:
            raise ValueError("successful results cannot contain an error")
        if self.status is ToolStatus.CANCELLED and (
            self.error is None or self.error.category is not ToolErrorCategory.CANCELLED
        ):
            raise ValueError("cancelled results require a cancelled error")

    @classmethod
    def success(
        cls,
        summary: str,
        *,
        data: Mapping[str, JSONValue] | None = None,
        timing: ToolTiming | None = None,
        target_results: tuple[TargetResult, ...] = (),
        artifact_refs: tuple[str, ...] = (),
        truncated: bool = False,
    ) -> ToolResult:
        return cls(
            ToolStatus.SUCCESS,
            summary,
            data or {},
            None,
            timing or ToolTiming(0),
            target_results,
            artifact_refs,
            truncated,
        )

    @classmethod
    def partial(
        cls,
        summary: str,
        *,
        data: Mapping[str, JSONValue] | None = None,
        error: ToolErrorInfo | None = None,
        timing: ToolTiming | None = None,
        target_results: tuple[TargetResult, ...] = (),
        artifact_refs: tuple[str, ...] = (),
        truncated: bool = False,
    ) -> ToolResult:
        return cls(
            ToolStatus.PARTIAL,
            summary,
            data or {},
            error,
            timing or ToolTiming(0),
            target_results,
            artifact_refs,
            truncated,
        )

    @classmethod
    def failed(
        cls,
        error: ToolErrorInfo,
        *,
        summary: str | None = None,
        timing: ToolTiming | None = None,
        target_results: tuple[TargetResult, ...] = (),
    ) -> ToolResult:
        return cls(
            ToolStatus.FAILED,
            summary or error.safe_message,
            {},
            error,
            timing or ToolTiming(0),
            target_results,
        )

    @classmethod
    def denied(cls, error: ToolErrorInfo, *, summary: str | None = None) -> ToolResult:
        return cls(
            ToolStatus.DENIED,
            summary or error.safe_message,
            {},
            error,
            ToolTiming(0),
        )

    @classmethod
    def cancelled(
        cls,
        error: ToolErrorInfo,
        *,
        summary: str | None = None,
        target_results: tuple[TargetResult, ...] = (),
    ) -> ToolResult:
        return cls(
            ToolStatus.CANCELLED,
            summary or error.safe_message,
            {},
            error,
            ToolTiming(0),
            target_results,
        )


class ToolPresentationFact(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str = Field(min_length=1, max_length=160)
    value: str = Field(min_length=1, max_length=1_024)


class ToolPresentationPayload(BaseModel):
    """Pure, replayable presentation that is safe for all product clients."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    title: str = Field(min_length=1, max_length=160)
    summary: str = Field(min_length=1, max_length=1_024)
    facts: tuple[ToolPresentationFact, ...] = Field(default=(), max_length=16)
    artifact_refs: tuple[str, ...] = Field(default=(), max_length=16)
    citations: tuple[str, ...] = Field(default=(), max_length=16)

    @field_validator("artifact_refs", "citations")
    @classmethod
    def require_controlled_refs(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if any(not (item.startswith("artifact://") or item.startswith("/") or item.startswith("resource://")) for item in values):
            raise ValueError("presentation references must use controlled identifiers")
        return values


PresentationProjector = Callable[[Mapping[str, Any], ToolResult], ToolPresentationPayload]


_TOOL_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{2,63}$")


class ToolEffectKind(StrEnum):
    NONE = "none"
    READ = "read"
    WRITE = "write"
    DYNAMIC = "dynamic"


class ToolEffectMode(StrEnum):
    STATIC = "static"
    DYNAMIC = "dynamic"


class ToolProgressKind(StrEnum):
    NONE = "none"
    ENVIRONMENT_CONTEXT = "environment_context"
    INVESTIGATION = "investigation"
    CALCULATION = "calculation"
    USER_INPUT = "user_input"
    LOCAL_EXECUTION = "local_execution"
    REMOTE_EXECUTION = "remote_execution"
    PLAN = "plan"
    WORKSPACE = "workspace"
    WEB = "web"


class ToolConvergenceGroup(StrEnum):
    DEFAULT = "default"
    CONTEXT = "context"
    REMOTE_EXECUTION = "remote_execution"
    CALCULATION = "calculation"
    INTERACTION = "interaction"
    LOCAL_EXECUTION = "local_execution"


def validate_tool_name(name: str) -> str:
    if not _TOOL_NAME_PATTERN.fullmatch(name):
        raise ValueError(f"invalid tool name: {name}")
    return name


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    name: str
    description: str
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    read_only: bool
    concurrency_safe: bool
    exclusive: bool
    idempotent: bool
    risk: ToolRisk
    timeout_seconds: float
    effect_kind: ToolEffectKind = ToolEffectKind.NONE
    effect_mode: ToolEffectMode = ToolEffectMode.STATIC
    progress_kind: ToolProgressKind = ToolProgressKind.NONE
    convergence_group: ToolConvergenceGroup = ToolConvergenceGroup.DEFAULT
    protocol: CapabilityProtocol = CapabilityProtocol.INTERNAL
    target_kind: ToolTargetKind = ToolTargetKind.HOST_SET
    operation_family: str = ""
    scope_description: str = ""
    authority_owner: str = ""
    may_suspend: bool = False
    replay_semantics: ReplaySemantics = ReplaySemantics.REPLAY_SAFE
    verification_factory: VerificationFactory | None = None
    max_attempts: int = 1
    validation_error_projector: ValidationErrorProjector | None = None
    presentation_projector: PresentationProjector | None = None

    def __post_init__(self) -> None:
        validate_tool_name(self.name)
        if not self.description.strip():
            raise ValueError("tool description must not be empty")
        if not issubclass(self.input_model, BaseModel) or not issubclass(
            self.output_model, BaseModel
        ):
            raise TypeError("tool schemas must be Pydantic BaseModel classes")
        if self.timeout_seconds <= 0:
            raise ValueError("tool timeout must be positive")
        if not isinstance(self.effect_kind, ToolEffectKind):
            raise TypeError("effect_kind must be ToolEffectKind")
        if not isinstance(self.effect_mode, ToolEffectMode):
            raise TypeError("effect_mode must be ToolEffectMode")
        if self.effect_mode is ToolEffectMode.DYNAMIC:
            if self.effect_kind is not ToolEffectKind.DYNAMIC or self.read_only:
                raise ValueError("dynamic-effect tools must declare dynamic kind and not read-only")
        elif self.effect_kind is ToolEffectKind.DYNAMIC:
            raise ValueError("dynamic effect kind requires dynamic effect mode")
        if not isinstance(self.progress_kind, ToolProgressKind):
            raise TypeError("progress_kind must be ToolProgressKind")
        if not isinstance(self.convergence_group, ToolConvergenceGroup):
            raise TypeError("convergence_group must be ToolConvergenceGroup")
        if not self.operation_family.strip():
            raise ValueError("operation_family must not be blank")
        if not self.authority_owner.strip():
            raise ValueError("authority_owner must not be blank")
        if not 1 <= self.max_attempts <= 3:
            raise ValueError("max_attempts must be between 1 and 3")
        if not self.read_only and (
            self.concurrency_safe or not self.exclusive or self.max_attempts != 1
        ):
            raise ValueError(
                "write tools must be exclusive, non-concurrent, and single-attempt"
            )
        if self.max_attempts > 1 and not (self.read_only and self.idempotent):
            raise ValueError("retries require a read-only idempotent tool")
        if not self.read_only and self.verification_factory is None:
            raise ValueError("side-effecting Tools require a verification factory")
        if self.may_suspend and self.concurrency_safe:
            raise ValueError("suspending Tools cannot be concurrency-safe")

    @property
    def schema_hash(self) -> str:
        payload = json.dumps(
            self.input_model.model_json_schema(),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    @property
    def definition_hash(self) -> str:
        """Hash the complete immutable Tool contract, not only its input schema."""
        payload = {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_model.model_json_schema(),
            "output_schema": self.output_model.model_json_schema(),
            "read_only": self.read_only,
            "effect_kind": self.effect_kind.value,
            "effect_mode": self.effect_mode.value,
            "risk": self.risk.value,
            "protocol": self.protocol.value,
            "target_kind": self.target_kind.value,
            "concurrency_safe": self.concurrency_safe,
            "exclusive": self.exclusive,
            "idempotent": self.idempotent,
            "max_attempts": self.max_attempts,
            "timeout_seconds": self.timeout_seconds,
            "may_suspend": self.may_suspend,
            "replay_semantics": self.replay_semantics.value,
            "operation_family": self.operation_family,
            "authority_owner": self.authority_owner,
            "progress_kind": self.progress_kind.value,
            "convergence_group": self.convergence_group.value,
            "scope_description": self.scope_description,
        }
        return hashlib.sha256(json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        ).encode("utf-8")).hexdigest()

    def to_llm_spec(self) -> LLMToolSpec:
        return LLMToolSpec(
            name=self.name,
            description=self.description,
            input_schema=self.input_model.model_json_schema(),
        )


class SessionToolAuthorizer(Protocol):
    async def authorize(
        self,
        definition: ToolDefinition,
        arguments: Mapping[str, Any],
        target_ids: tuple[str, ...],
        *,
        session_id: str | None,
        workspace_root: str | None,
        actor_id: str,
        policy_version: str,
        identity_refs: tuple[str, ...] = (),
        effect_class: str | None = None,
        tool_binding_hash: str | None = None,
    ) -> SessionAuthorizationDecision: ...

    async def matching_grant_id(
        self,
        definition: ToolDefinition,
        arguments: Mapping[str, Any],
        target_ids: tuple[str, ...],
        *,
        session_id: str | None,
        workspace_root: str | None,
        actor_id: str,
        policy_version: str,
        identity_refs: tuple[str, ...] = (),
        effect_class: str | None = None,
        tool_binding_hash: str | None = None,
    ) -> str | None: ...


@dataclass(frozen=True, slots=True)
class ToolCallIntent:
    call_id: str
    tool_name: str
    arguments_json: str = field(repr=False)
    requested_by_model: bool = True

    def __post_init__(self) -> None:
        if not self.call_id or not self.tool_name:
            raise ValueError("tool intent identifiers must not be empty")


@dataclass(frozen=True, slots=True)
class ToolExecutionContext:
    run_id: str
    actor_id: str
    environment_id: str
    target_ids: tuple[str, ...]
    attempt: int
    call_id: str | None = None
    session_id: str | None = None
    session_revision: int | None = None
    root_user_message_id: str | None = None
    prepared_action_id: str | None = None
    prepared_action_hash: str | None = None
    dispatch_token: str | None = None
    approval_id: str | None = None
    authorization_id: str | None = None
    cancellation: CancellationToken | None = None
    events: EventEmitter | None = None

    workspace_root: str | None = None
    local_execution: FrozenLocalExecution | None = None
    execution_snapshot: ExecutionSnapshot | None = None
    project_access: ProjectAccessContext | None = None
    disabled_plugin_ids: frozenset[str] = frozenset()

@dataclass(frozen=True, slots=True)
class ToolHandlerOutput:
    data: Mapping[str, Any]
    model_text: str = field(repr=False)
    raw_output: str | None = field(default=None, repr=False)
    target_results: tuple[TargetResult, ...] = ()
    status: ToolStatus | None = None
    error: ToolErrorInfo | None = None
    verification: "ToolVerification | None" = None


@dataclass(frozen=True, slots=True)
class ToolVerification:
    disposition: Literal["passed", "failed", "unavailable"]
    safe_summary: str

    def __post_init__(self) -> None:
        if not self.safe_summary.strip():
            raise ValueError("verification summary must not be blank")


class ToolReceipt(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    receipt_id: str = Field(min_length=1)
    prepared_action_id: str = Field(min_length=1)
    prepared_action_hash: str = Field(min_length=64, max_length=64)
    source_call_id: str = Field(min_length=1)
    dispatch_token: str = Field(min_length=1)
    result_status: ToolStatus
    result_digest: str = Field(min_length=64, max_length=64)
    evidence_refs: tuple[str, ...]
    committed_at: datetime

    @field_validator("committed_at")
    @classmethod
    def require_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("receipt timestamp must be UTC aware")
        return value


@dataclass(frozen=True, slots=True)
class ToolPrepareContext:
    actor_id: str
    session_id: str
    root_user_message_id: str
    source_run_id: str
    source_call_id: str
    environment_id: str
    workspace_root: str | None
    resolved_targets: tuple[str, ...] = ()
    project_access: ProjectAccessContext | None = None


VerificationFactory = Callable[[BaseModel, ToolPrepareContext], VerificationContract]


class PreparedOperation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    normalized_arguments: Mapping[str, Any]
    resolved_targets: tuple[str, ...]
    effect: EffectDescriptor
    preview: ActionPreview
    replay_semantics: ReplaySemantics
    verification_contract: VerificationContract | None
    execution_snapshot: ExecutionSnapshot | None = None


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    result: ToolResult
    interaction: object | None = None


@dataclass(frozen=True, slots=True)
class ReconcileContext:
    run_id: str
    session_id: str
    source_call_id: str
    correlation_id: str


@dataclass(frozen=True, slots=True)
class ReconcileResult:
    effect_state: Literal["known", "unknown"]
    output: ToolHandlerOutput | None = None


class TransportError(Exception):
    def __init__(self, safe_message: str = "Tool transport failed") -> None:
        self.safe_message = safe_message
        super().__init__(safe_message)
