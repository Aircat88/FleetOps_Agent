"""Stable contracts for governed local command execution."""

from __future__ import annotations

from enum import StrEnum
import hashlib
import json
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator


class LocalExecutionAction(StrEnum):
    START = "start"
    OBSERVE = "observe"
    KILL = "kill"


class LocalRetentionScope(StrEnum):
    RUN = "run"
    SESSION = "session"


class LocalRunCleanupReason(StrEnum):
    COMPLETED = "run_completed"
    FAILED = "run_failed"
    CANCELLED = "run_cancelled"


class LocalEffect(StrEnum):
    WORKSPACE_READ = "workspace_read"
    WORKSPACE_WRITE = "workspace_write"
    DEPENDENCY_CHANGE = "dependency_change"
    EXTERNAL_NETWORK = "external_network"
    PERSISTENT_PROCESS = "persistent_process"
    HOST = "host"
    SERVICE = "service"
    ACCOUNT = "account"
    REGISTRY = "registry"
    UNKNOWN = "unknown"


class AnalysisCompleteness(StrEnum):
    COMPLETE = "complete"
    INCOMPLETE = "incomplete"


class LocalProcessStatus(StrEnum):
    RUNNING = "running"
    EXITED = "exited"
    KILLED = "killed"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    ERROR = "error"


class ParsedCommandElement(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str
    ast_type: str


class ParsedRedirection(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    ast_type: str
    text: str
    target_text: str | None = None
    target_ast_type: str | None = None
    append: bool = False


class ParsedCommandSegment(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    elements: tuple[ParsedCommandElement, ...]
    invocation_operator: str
    redirections: tuple[ParsedRedirection, ...] = ()


class ParsedLocalCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    parser_id: str
    parser_version: str
    commands: tuple[ParsedCommandSegment, ...]
    token_kinds: tuple[str, ...]
    diagnostics: tuple[str, ...] = ()
    has_dynamic_expression: bool = False


class LocalCommandParserPort(Protocol):
    @property
    def parser_id(self) -> str: ...

    @property
    def parser_version(self) -> str: ...

    def parse(self, command_text: str) -> ParsedLocalCommand: ...


class LocalPathReference(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source: str
    resolved_path: str
    evidence: str


class EffectEvidence(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    effect: LocalEffect
    command_index: int
    reason_code: str
    provenance: str = "builtin_effect_rule:v1"
    confidence: Literal["high", "medium", "low"] = "high"


class LocalExecutionAnalysis(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    effects: frozenset[LocalEffect]
    path_references: tuple[LocalPathReference, ...]
    evidence: tuple[EffectEvidence, ...]
    completeness: AnalysisCompleteness
    reason_codes: tuple[str, ...]

    @model_validator(mode="after")
    def validate_analysis(self) -> LocalExecutionAnalysis:
        if self.completeness is AnalysisCompleteness.INCOMPLETE:
            if LocalEffect.UNKNOWN not in self.effects:
                raise ValueError("incomplete local analysis must include unknown effect")
        return self


class LocalExecutionSettingsSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    observe_window_ms: int = Field(gt=0)
    global_timeout_ms: int = Field(gt=0)
    pending_output_limit_chars: int = Field(gt=0)
    tail_output_limit_chars: int = Field(gt=0)
    doom_loop_threshold: int = Field(gt=0)
    termination_grace_ms: int = Field(gt=0)

    @property
    def digest(self) -> str:
        return stable_digest(self.model_dump(mode="json"))


class FrozenLocalExecution(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: str = "frozen-local-execution-v1"
    action: LocalExecutionAction
    shell_dialect: str = Field(pattern="^powershell$")
    original_command: str
    parsed_command: ParsedLocalCommand | None
    canonical_cwd: str
    analysis: LocalExecutionAnalysis
    session_id: str = Field(min_length=1)
    source_run_id: str = Field(min_length=1)
    source_call_id: str = Field(min_length=1)
    retention_scope: LocalRetentionScope
    process_id: str | None = None
    settings: LocalExecutionSettingsSnapshot
    parser_id: str
    parser_version: str
    policy_version: str = Field(min_length=1)
    executor_version: str = Field(min_length=1)
    execution_digest: str = Field(min_length=64, max_length=64)

    @model_validator(mode="after")
    def validate_shape(self) -> FrozenLocalExecution:
        if self.action is LocalExecutionAction.START:
            if not self.original_command.strip() or not self.canonical_cwd:
                raise ValueError("local process start shape is invalid")
            if self.parsed_command is None or self.process_id is not None:
                raise ValueError("local process start requires parsed command only")
        else:
            if self.process_id is None or self.original_command or self.canonical_cwd:
                raise ValueError("local process operation requires a process ID")
            if self.parsed_command is not None:
                raise ValueError("local process operation cannot carry parsed command")
        if (self.parser_id, self.parser_version) != (
            self.parsed_command.parser_id,
            self.parsed_command.parser_version,
        ) if self.parsed_command is not None else False:
            raise ValueError("local parser metadata is inconsistent")
        return self

    def digest_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude={"execution_digest"})


class LocalProcessHandle(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    process_id: str = Field(min_length=16)
    pid: int = Field(gt=0)
    started_at_ms: int = Field(gt=0)
    session_id: str = Field(min_length=1)
    source_run_id: str = Field(min_length=1)
    source_call_id: str = Field(min_length=1)
    retention_scope: LocalRetentionScope


class LocalProcessObservation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: LocalProcessStatus
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    process_id: str | None = None
    pid: int | None = None
    elapsed_ms: int = 0
    duration_ms: int = 0
    reason_code: str | None = None


class LocalExecutionHealthIssue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    code: Literal["audit_finalization_failed"] = "audit_finalization_failed"
    process_id: str = Field(min_length=16)
    audit_event: str = Field(min_length=1)


class LocalProcessLaunch(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    command: str = Field(min_length=1)
    canonical_cwd: str = Field(min_length=1)
    settings: LocalExecutionSettingsSnapshot


class LocalDriverProcessHandle(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    driver_id: str = Field(min_length=16)
    pid: int = Field(gt=0)
    started_at_ms: int = Field(gt=0)


class LocalProcessDriverPort(Protocol):
    @property
    def executor_version(self) -> str: ...

    async def start(
        self, launch: LocalProcessLaunch
    ) -> tuple[LocalDriverProcessHandle, LocalProcessObservation]: ...

    async def observe(self, driver_id: str) -> LocalProcessObservation: ...

    async def kill(
        self, driver_id: str, reason: str
    ) -> LocalProcessObservation: ...

    async def cleanup_all(self) -> None: ...


class LocalExecutionPort(Protocol):
    async def start(self, execution: FrozenLocalExecution) -> LocalProcessObservation: ...

    async def observe(self, execution: FrozenLocalExecution) -> LocalProcessObservation: ...

    async def kill(self, execution: FrozenLocalExecution) -> LocalProcessObservation: ...

    async def active_processes(self, session_id: str) -> tuple[LocalProcessHandle, ...]: ...

    async def cleanup_run(
        self,
        session_id: str,
        run_id: str,
        reason: LocalRunCleanupReason = LocalRunCleanupReason.CANCELLED,
    ) -> None: ...

    async def cleanup_session(
        self, session_id: str, reason: str = "session_closed"
    ) -> None: ...

    async def cleanup_all(self) -> None: ...

    async def health_issues(self) -> tuple[LocalExecutionHealthIssue, ...]: ...

    async def retry_audit_finalizations(self) -> tuple[LocalExecutionHealthIssue, ...]: ...


def stable_digest(value: object) -> str:
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def verify_local_execution_digest(execution: FrozenLocalExecution) -> bool:
    return stable_digest(execution.digest_payload()) == execution.execution_digest


def local_actual_effect(execution: FrozenLocalExecution) -> Literal["read", "write", "unknown"]:
    """Derive the one governance effect from a frozen local invocation."""
    if execution.action is LocalExecutionAction.OBSERVE:
        return "read"
    if execution.action is LocalExecutionAction.KILL:
        return "write"
    if execution.analysis.completeness is AnalysisCompleteness.INCOMPLETE:
        return "unknown"
    if (
        execution.retention_scope is LocalRetentionScope.RUN
        and execution.analysis.effects <= {LocalEffect.WORKSPACE_READ}
    ):
        return "read"
    return "write"
