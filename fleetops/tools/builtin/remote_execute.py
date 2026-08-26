"""Single approval-gated entry point for arbitrary managed-host Bash commands."""

from __future__ import annotations

import json
from pathlib import PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from fleetops.application.ports.policy import CapabilityProtocol
from fleetops.application.ports.remote_access import DispatchStatus, EffectStatus
from fleetops.application.services.prepared_action_service import (
    RemoteExecutionSnapshot, ReplaySemantics,
)
from fleetops.application.services.remote_execution_service import (
    RemoteExecutionRequest, RemoteExecutionService,
)
from fleetops.application.services.verification_service import VerificationContract
from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.types import (
    ReconcileContext, ReconcileResult, TargetResult, ToolConvergenceGroup,
    ToolDefinition, ToolEffectKind, ToolErrorCategory, ToolErrorInfo,
    ToolExecutionContext, ToolHandlerOutput, ToolPrepareContext, ToolProgressKind,
    ToolRisk, ToolStatus, ToolTargetKind, ToolVerification,
)


TOOL_NAME = "remote_execute"


class RemoteVerificationCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    command_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    argv: tuple[str, ...] = Field(min_length=1, max_length=32)
    timeout_seconds: float = Field(default=30, ge=1, le=300)

    @field_validator("argv")
    @classmethod
    def valid_argv(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not item or len(item) > 4096 or any(ord(char) < 32 for char in item) for item in value):
            raise ValueError("verification argv items must be non-empty and contain no control characters")
        if not _is_read_only_verification(value):
            raise ValueError("verification command must use a supported read-only argv form")
        return value


class RemoteExecuteInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    target_ids: tuple[str, ...] = Field(min_length=1, max_length=32)
    command: str = Field(min_length=1, max_length=100_000)
    working_directory: str | None = Field(default=None, max_length=4096)
    description: str = Field(min_length=1, max_length=2_000)
    timeout_seconds: float = Field(default=60, ge=1, le=900)
    verification_commands: tuple[RemoteVerificationCommand, ...] = Field(default=(), max_length=16)

    @field_validator("target_ids")
    @classmethod
    def unique_targets(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("target_ids must be unique")
        return value

    @field_validator("command", "description")
    @classmethod
    def no_nulls(cls, value: str) -> str:
        if "\x00" in value or not value.strip():
            raise ValueError("remote command fields must not be blank or contain null bytes")
        return value

    @field_validator("working_directory")
    @classmethod
    def absolute_directory(cls, value: str | None) -> str | None:
        if value is None:
            return None
        path = PurePosixPath(value)
        if "\x00" in value or not path.is_absolute() or ".." in path.parts:
            raise ValueError("working_directory must be an absolute normalized POSIX path")
        return path.as_posix()

    @model_validator(mode="after")
    def unique_verification_ids(self) -> "RemoteExecuteInput":
        ids = tuple(item.command_id for item in self.verification_commands)
        if len(set(ids)) != len(ids):
            raise ValueError("verification command IDs must be unique")
        return self


class RemoteVerificationResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    command_id: str
    argv: tuple[str, ...]
    exit_status: int | None
    stdout: str
    stderr: str
    duration_ms: int = Field(ge=0)
    status: Literal["passed", "failed"]
    error_code: str | None


class RemoteExecuteTargetResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    target_id: str
    working_directory: str
    dispatch_status: str
    effect_status: str
    exit_status: int | None
    stdout: str
    stderr: str
    duration_ms: int = Field(ge=0)
    error_code: str | None
    verifications: tuple[RemoteVerificationResult, ...]


class RemoteExecuteOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    results: tuple[RemoteExecuteTargetResult, ...]
    reconciliation: tuple["RemoteReconciliationTargetResult", ...] = ()


class RemoteReconciliationTargetResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    target_id: str
    working_directory: str
    verifications: tuple[RemoteVerificationResult, ...]


def _verification(request: BaseModel, context: ToolPrepareContext) -> VerificationContract:
    assert isinstance(request, RemoteExecuteInput)
    return VerificationContract(
        contract_id=f"remote-execute:{context.source_call_id}", required=True, owner="tool",
        method="declared_remote_verification", target_refs=request.target_ids,
        success_criteria={"all_declared_commands_exit_zero": True}, unavailable_policy="block",
    )


class RemoteExecuteTool(FleetOpsTool):
    name = TOOL_NAME
    description = (
        "Run one complete Bash command or script on selected managed Linux servers. "
        "Every call requires a one-time approval and runs targets in the supplied order."
    )
    input_model = RemoteExecuteInput
    output_model = RemoteExecuteOutput

    def __init__(self, execution: RemoteExecutionService) -> None:
        self._execution = execution

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name, description=self.description, input_model=self.input_model,
            output_model=self.output_model, read_only=False, concurrency_safe=False,
            exclusive=True, idempotent=False, risk=ToolRisk.HIGH, timeout_seconds=920,
            effect_kind=ToolEffectKind.WRITE, progress_kind=ToolProgressKind.REMOTE_EXECUTION,
            convergence_group=ToolConvergenceGroup.REMOTE_EXECUTION,
            protocol=CapabilityProtocol.REMOTE_SHELL, target_kind=ToolTargetKind.HOST_SET,
            operation_family="remote.execute", scope_description="approved Bash command on managed hosts",
            authority_owner="remote_execution", replay_semantics=ReplaySemantics.NON_REPLAYABLE,
            verification_factory=_verification,
        )

    async def prepare(self, request: BaseModel, context: ToolPrepareContext):
        operation = await super().prepare(request, context)
        assert isinstance(request, RemoteExecuteInput)
        hosts = await self._execution.freeze_hosts(request.target_ids)
        return operation.model_copy(update={
            "execution_snapshot": RemoteExecutionSnapshot(
                hosts=hosts,
                command=request.command,
                working_directories=tuple(
                    request.working_directory or item.working_directory for item in hosts
                ),
                verification_commands=tuple(item.argv for item in request.verification_commands),
            ),
        })

    async def execute(
        self, request: BaseModel, context: ToolExecutionContext
    ) -> ToolHandlerOutput:
        if not isinstance(request, RemoteExecuteInput):
            raise TypeError("remote_execute received an invalid request")
        if request.target_ids != context.target_ids:
            raise ValueError("resolved targets do not match the frozen command targets")
        snapshot = context.execution_snapshot
        if not isinstance(snapshot, RemoteExecutionSnapshot):
            raise PermissionError("Remote execution requires a frozen execution snapshot")
        if (
            snapshot.command != request.command
            or snapshot.verification_commands != tuple(item.argv for item in request.verification_commands)
            or snapshot.working_directories != tuple(
                request.working_directory or item.working_directory
                for item in snapshot.hosts
            )
            or not await self._execution.snapshot_is_current(snapshot.hosts)
        ):
            raise PermissionError("Remote command configuration changed after approval")
        data = await self._execution.execute(RemoteExecutionRequest(
            target_ids=request.target_ids, command=request.command,
            working_directory=request.working_directory, timeout_seconds=request.timeout_seconds,
            verification_commands=request.verification_commands,
        ), working_directories=dict(zip(request.target_ids, snapshot.working_directories, strict=True)))
        output = RemoteExecuteOutput.model_validate({"results": data})
        target_results = tuple(_target_result(item) for item in output.results)
        unknown = any(item.effect_status == EffectStatus.UNKNOWN.value for item in output.results)
        if unknown:
            # The Runtime owns reconciliation and unknown-effect persistence. Returning a
            # normal failed result here would incorrectly finalize the dispatch as known.
            raise RemoteEffectUnknownError()
        failed = any(item.status is not ToolStatus.SUCCESS for item in target_results)
        return ToolHandlerOutput(
            data=output.model_dump(mode="json"),
            model_text=(
                f"Remote command completed on {sum(item.status is ToolStatus.SUCCESS for item in target_results)} "
                f"of {len(target_results)} target(s)."
            ),
            raw_output=json.dumps(output.model_dump(mode="json"), ensure_ascii=False),
            target_results=target_results,
            verification=ToolVerification(
                "unavailable" if unknown else "failed" if failed else "passed",
                "Remote command effect is unknown." if unknown else
                "Remote command or declared verification failed." if failed else
                "Remote command and all declared verification commands succeeded.",
            ),
        )

    async def reconcile(
        self, operation, context: ReconcileContext
    ) -> ReconcileResult:
        request = RemoteExecuteInput.model_validate(operation.normalized_arguments)
        snapshot = operation.execution_snapshot
        if not isinstance(snapshot, RemoteExecutionSnapshot):
            return ReconcileResult(effect_state="unknown")
        if not request.verification_commands:
            return ReconcileResult(effect_state="unknown")
        # Reconciliation deliberately runs only the user-declared read checks;
        # it never replays the original command.
        results = await self._execution.verify_only(
            request.target_ids,
            request.verification_commands,
            working_directories=dict(zip(
                request.target_ids,
                snapshot.working_directories,
                strict=True,
            )),
        )
        del context
        reconciliation = tuple(RemoteReconciliationTargetResult.model_validate(item) for item in results)
        if not all(
            verification.status == "passed"
            for target in reconciliation
            for verification in target.verifications
        ):
            return ReconcileResult(effect_state="unknown")
        output = RemoteExecuteOutput(results=(), reconciliation=reconciliation)
        return ReconcileResult(
            effect_state="known",
            output=ToolHandlerOutput(
                data=output.model_dump(mode="json"),
                model_text=(
                    "Remote command receipt was unavailable; all declared read-only "
                    "verification commands now pass."
                ),
                raw_output=json.dumps(output.model_dump(mode="json"), ensure_ascii=False),
                target_results=tuple(
                    TargetResult(item.target_id, ToolStatus.SUCCESS, {"reconciled": True})
                    for item in reconciliation
                ),
                status=ToolStatus.SUCCESS,
                verification=ToolVerification(
                    "passed",
                    "All declared read-only remote verification commands passed during reconciliation.",
                ),
            ),
        )


def _target_result(item: RemoteExecuteTargetResult) -> TargetResult:
    verifications_ok = all(value.status == "passed" for value in item.verifications)
    if (
        item.dispatch_status == DispatchStatus.ACKNOWLEDGED.value
        and item.effect_status == EffectStatus.SUCCEEDED.value
        and item.exit_status == 0
        and verifications_ok
    ):
        return TargetResult(item.target_id, ToolStatus.SUCCESS, {"exit_status": 0})
    code = item.error_code or (
        "remote_effect_unknown" if item.effect_status == EffectStatus.UNKNOWN.value else
        "remote_verification_failed" if not verifications_ok else "remote_command_failed"
    )
    return TargetResult(
        item.target_id, ToolStatus.FAILED, {"exit_status": item.exit_status},
        ToolErrorInfo(
            code, ToolErrorCategory.REMOTE_EXECUTION,
            "Remote command did not complete successfully.",
            failed_precondition="remote_command_success",
        ),
    )


_READ_ONLY_PROGRAMS = frozenset({
    "cat", "cmp", "diff", "grep", "head", "ls", "sha256sum", "stat", "tail", "test", "wc",
})


class RemoteEffectUnknownError(RuntimeError):
    def __init__(self) -> None:
        super().__init__("Remote command effect is unknown after dispatch")


def _is_read_only_verification(argv: tuple[str, ...]) -> bool:
    """Allow only argv programs whose supported forms cannot mutate a host."""

    program = PurePosixPath(argv[0]).name
    if program in _READ_ONLY_PROGRAMS:
        return not any(argument in {"-i", "--in-place"} for argument in argv[1:])
    if program == "systemctl":
        return len(argv) >= 2 and argv[1] in {"is-active", "is-failed", "show", "status"}
    if program == "journalctl":
        return not any(
            argument in {"--rotate", "--flush", "--sync"}
            or argument.startswith("--vacuum")
            for argument in argv[1:]
        )
    return False


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    return RemoteExecuteTool(RemoteExecutionService(dependencies.remote_access))
