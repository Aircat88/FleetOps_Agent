"""Typed Tool definitions, intents, execution requests, and results.

Adapted from internal reference:
design_guidelines/参考代码/hello_agents/tools/response.py and errors.py.
FleetOps changes: complete status invariants, typed schemas, target-level results,
evidence references, and a strict separation between intent and execution.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
import re
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from fleetops.agent_runtime.events import JSONValue
from fleetops.llm.types import LLMToolSpec

if TYPE_CHECKING:
    from fleetops.agent_runtime.tools.invoker import ToolHandler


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
    HOST_SET = "host_set"
    ENVIRONMENT = "environment"


class ToolErrorCategory(StrEnum):
    VALIDATION = "validation"
    PERMISSION = "permission"
    TIMEOUT = "timeout"
    TRANSPORT = "transport"
    REMOTE_EXECUTION = "remote_execution"
    INTERNAL = "internal"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class ToolErrorInfo:
    code: str
    category: ToolErrorCategory
    safe_message: str
    retryable: bool

    def __post_init__(self) -> None:
        if not self.code or not self.safe_message:
            raise ValueError("tool error code and safe_message must not be empty")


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
    evidence_refs: tuple[str, ...] = ()
    raw_output_ref: str | None = None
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
        evidence_refs: tuple[str, ...] = (),
        raw_output_ref: str | None = None,
        truncated: bool = False,
    ) -> ToolResult:
        return cls(
            ToolStatus.SUCCESS,
            summary,
            data or {},
            None,
            timing or ToolTiming(0),
            target_results,
            evidence_refs,
            raw_output_ref,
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
        evidence_refs: tuple[str, ...] = (),
        raw_output_ref: str | None = None,
        truncated: bool = False,
    ) -> ToolResult:
        return cls(
            ToolStatus.PARTIAL,
            summary,
            data or {},
            error,
            timing or ToolTiming(0),
            target_results,
            evidence_refs,
            raw_output_ref,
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
    def denied(
        cls,
        error: ToolErrorInfo,
        *,
        summary: str | None = None,
    ) -> ToolResult:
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


_TOOL_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_.-]{2,63}$")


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
    target_kind: ToolTargetKind = ToolTargetKind.HOST_SET
    max_attempts: int = 1

    def __post_init__(self) -> None:
        if not _TOOL_NAME_PATTERN.fullmatch(self.name):
            raise ValueError("invalid tool name")
        if not self.description:
            raise ValueError("tool description must not be empty")
        if not issubclass(self.input_model, BaseModel) or not issubclass(
            self.output_model, BaseModel
        ):
            raise TypeError("tool schemas must be Pydantic BaseModel classes")
        if self.timeout_seconds <= 0:
            raise ValueError("tool timeout must be positive")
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

    def to_llm_spec(self) -> LLMToolSpec:
        return LLMToolSpec(
            name=self.name,
            description=self.description,
            input_schema=self.input_model.model_json_schema(),
        )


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
class ToolExecutionRequest:
    intent: ToolCallIntent
    definition: ToolDefinition
    input: BaseModel
    target_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.intent.tool_name != self.definition.name:
            raise ValueError("intent and definition names do not match")
        if not self.target_ids:
            raise ValueError("execution request requires at least one target")


@dataclass(frozen=True, slots=True)
class ToolRegistration:
    definition: ToolDefinition
    handler: ToolHandler
