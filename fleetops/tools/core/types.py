"""Authoritative contracts shared by every FleetOps Tool."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
import re
import hashlib
import json
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from fleetops.agent_runtime.events import JSONValue
from fleetops.agent_runtime.events import EventEmitter
from fleetops.agent_runtime.run_context import CancellationToken
from fleetops.llm.types import LLMToolSpec
from fleetops.application.ports.policy import CapabilityProtocol
from fleetops.application.ports.local_execution import FrozenLocalExecution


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


class ToolDirective(StrEnum):
    CONTINUE_REASONING = "continue_reasoning"
    REQUEST_TASK_PLAN = "request_task_plan"
    RESUME_TASK_PLAN = "resume_task_plan"
    AWAIT_USER_INPUT = "await_user_input"
    AWAIT_APPROVAL = "await_approval"
    AWAIT_PLAN_APPROVAL = "await_plan_approval"


class SessionAuthorizationDecision(StrEnum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"
    REPLAN = "replan"


class ToolErrorCategory(StrEnum):
    VALIDATION = "validation"
    PERMISSION = "permission"
    TIMEOUT = "timeout"
    TRANSPORT = "transport"
    REMOTE_EXECUTION = "remote_execution"
    LOCAL_EXECUTION = "local_execution"
    INTERNAL = "internal"
    CANCELLED = "cancelled"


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
    retryable: bool
    issues: tuple[ToolValidationIssue, ...] = ()
    stage: str | None = None
    batch_id: str | None = None
    step_id: str | None = None
    target_id: str | None = None

    def __post_init__(self) -> None:
        if not self.code or not self.safe_message:
            raise ValueError("tool error code and safe_message must not be empty")
        if self.category is not ToolErrorCategory.VALIDATION and self.issues:
            raise ValueError("only validation errors may contain validation issues")
        location = (self.batch_id, self.step_id, self.target_id)
        if self.stage is None and any(location):
            raise ValueError("tool error location requires a stage")
        if self.stage is not None and not all(location):
            raise ValueError("tool error stage requires a complete location")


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


_TOOL_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{2,63}$")


class ToolEffectKind(StrEnum):
    NONE = "none"
    READ = "read"
    WRITE = "write"


class ToolProgressKind(StrEnum):
    NONE = "none"
    ENVIRONMENT_CONTEXT = "environment_context"
    INVESTIGATION = "investigation"
    CALCULATION = "calculation"
    USER_INPUT = "user_input"
    LOCAL_EXECUTION = "local_execution"
    CONTROLLED_EXECUTION = "controlled_execution"
    PLAN = "plan"
    WORKSPACE = "workspace"
    WEB = "web"
    FILE_TRANSFER = "file_transfer"


class ToolConvergenceGroup(StrEnum):
    DEFAULT = "default"
    CONTEXT = "context"
    REMOTE_EXECUTION = "remote_execution"
    CALCULATION = "calculation"
    INTERACTION = "interaction"
    LOCAL_EXECUTION = "local_execution"
    CONTROLLED_EXECUTION = "controlled_execution"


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
    progress_kind: ToolProgressKind = ToolProgressKind.NONE
    convergence_group: ToolConvergenceGroup = ToolConvergenceGroup.DEFAULT
    protocol: CapabilityProtocol = CapabilityProtocol.INTERNAL
    target_kind: ToolTargetKind = ToolTargetKind.HOST_SET
    operation_family: str = "generic"
    scope_description: str = ""
    allowed_directives: frozenset[ToolDirective] = frozenset(
        {ToolDirective.CONTINUE_REASONING}
    )
    max_attempts: int = 1
    validation_error_projector: ValidationErrorProjector | None = None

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
        if not isinstance(self.progress_kind, ToolProgressKind):
            raise TypeError("progress_kind must be ToolProgressKind")
        if not isinstance(self.convergence_group, ToolConvergenceGroup):
            raise TypeError("convergence_group must be ToolConvergenceGroup")
        if not self.operation_family.strip():
            raise ValueError("operation_family must not be blank")
        if not self.allowed_directives:
            raise ValueError("allowed_directives must not be empty")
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

    @property
    def may_suspend(self) -> bool:
        return any(
            directive is not ToolDirective.CONTINUE_REASONING
            for directive in self.allowed_directives
        )

    @property
    def schema_hash(self) -> str:
        payload = json.dumps(
            self.input_model.model_json_schema(),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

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
    ) -> SessionAuthorizationDecision: ...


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
    plan_id: str | None = None
    action_plan_hash: str | None = None
    approval_id: str | None = None
    authorization_id: str | None = None
    cancellation: CancellationToken | None = None
    events: EventEmitter | None = None

    workspace_root: str | None = None
    local_execution: FrozenLocalExecution | None = None

@dataclass(frozen=True, slots=True)
class ToolHandlerOutput:
    data: Mapping[str, Any]
    model_text: str = field(repr=False)
    raw_output: str | None = field(default=None, repr=False)
    target_results: tuple[TargetResult, ...] = ()
    status: ToolStatus | None = None
    error: ToolErrorInfo | None = None


@dataclass(frozen=True, slots=True)
class ToolHandlerOutcome:
    output: ToolHandlerOutput
    directive: ToolDirective
    directive_payload: BaseModel | None = None


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    result: ToolResult
    directive: ToolDirective
    directive_payload: BaseModel | None = None


class TransportError(Exception):
    def __init__(self, safe_message: str = "Tool transport failed") -> None:
        self.safe_message = safe_message
        super().__init__(safe_message)
