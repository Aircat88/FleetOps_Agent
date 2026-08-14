"""Approval-gated execution of complete model-generated controlled Shell plans."""

from __future__ import annotations

from pathlib import PurePosixPath
import json
import shlex
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from pydantic_core import PydanticCustomError

from fleetops.agent_runtime.events import RuntimeEventType
from fleetops.application.ports.policy import CapabilityProtocol
from fleetops.application.services.controlled_execution_service import (
    ControlledExecutionService,
    ExecutionCorrelation,
)
from fleetops.application.services.prepared_action_service import ReplaySemantics
from fleetops.application.services.verification_service import VerificationContract
from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.types import (
    TargetResult,
    ToolConvergenceGroup,
    ToolDefinition,
    ToolErrorCategory,
    ToolErrorInfo,
    ToolExecutionContext,
    ToolHandlerOutput,
    ToolPrepareContext,
    ToolRisk,
    ToolEffectKind,
    ToolProgressKind,
    ToolStatus,
    ToolTargetKind,
    ToolValidationIssue,
    ToolVerification,
)


TOOL_NAME = "linux_execute_controlled_commands"
PLAN_LEVEL_INVARIANTS = (
    "step_id values are globally unique across every write and verification step in all batches.",
    "batch_id values are globally unique.",
    "the first batch contains exactly one canary target.",
    "ordered batch targets exactly equal top-level target_ids.",
    "every target has 1..4 write steps and 1..4 verification steps.",
    "the whole plan has at most 12 remote steps and at most 100 seconds of summed step timeouts.",
)

TOOL_DESCRIPTION = (
    "Submit one complete, approval-gated Shell change plan for exact trusted demo host "
    "IDs. Investigate inventory and deployment facts first. Describe every write command with "
    "a confirmed absolute executable path, structured argv, and an explicit restricted elevation "
    "mode; the runtime renders the only command that can be approved and executed. Include a single-target "
    "first canary batch, all later targets, and structured argv verification with assertions "
    "or assertions over a prior write-step result covering every user-requested acceptance condition. "
    "Verification executable paths must "
    "come from successful investigation, not platform assumptions. Existing healthy state "
    "alone does not prove that a requested restart occurred. Commands are limited to the governed "
    "Bash subset; the trusted Inventory supplies the working directory, and the complete "
    "execution scope is frozen before approval. Approval never permits changing it. This "
    "Tool is only for an explicit user-requested test-environment change and must be called "
    "alone. It does not reveal which concrete service-manager commands Policy permits. "
    "Plan-level invariants: "
    + " ".join(f"- {item}" for item in PLAN_LEVEL_INVARIANTS)
)

_ID_PATTERN = r"^[a-z][a-z0-9_-]{0,63}$"


def _verification(request: BaseModel, context: ToolPrepareContext) -> VerificationContract:
    assert isinstance(request, ExecuteControlledCommandsInput)
    return VerificationContract(
        contract_id=f"controlled-execution:{context.source_call_id}",
        required=True,
        owner="tool",
        method="declared_verification_steps",
        target_refs=request.target_ids,
        success_criteria={"all_declared_assertions_pass": True},
        unavailable_policy="block",
    )


def _contains_control_character(value: str) -> bool:
    return any(ord(character) < 32 or ord(character) == 127 for character in value)


def render_controlled_command(
    executable: str, argv: tuple[str, ...], elevation: str
) -> str:
    tokens = (executable, *argv)
    if elevation == "sudo_non_interactive":
        tokens = ("sudo", "-n", *tokens)
    return shlex.join(tokens)


class ControlledCommandSpec(BaseModel):
    """Untrusted model intent rendered once into the approved Shell command."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    executable: str = Field(min_length=1, max_length=2048)
    argv: tuple[str, ...] = Field(default=(), max_length=30)
    elevation: Literal["none", "sudo_non_interactive"] = "none"

    @field_validator("executable")
    @classmethod
    def require_absolute_executable(cls, value: str) -> str:
        if (
            _contains_control_character(value)
            or not PurePosixPath(value).is_absolute()
            or value == "/"
        ):
            raise PydanticCustomError(
                "command_executable_not_absolute",
                "controlled command executable must be an absolute POSIX path",
            )
        return value

    @field_validator("argv")
    @classmethod
    def bound_argv(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(
            not item or len(item) > 2048 or _contains_control_character(item)
            for item in value
        ):
            raise PydanticCustomError(
                "command_argument_invalid",
                "controlled command argv items must be non-empty and bounded",
            )
        return value

    @property
    def canonical_text(self) -> str:
        return render_controlled_command(self.executable, self.argv, self.elevation)


class ControlledWriteStep(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    step_id: str = Field(
        pattern=_ID_PATTERN,
        description=(
            "Globally unique across the entire plan, including write and verification "
            "steps in every batch; for example change_app01 or verify_process_app01."
        ),
    )
    target_id: str = Field(min_length=1, max_length=128)
    command: ControlledCommandSpec
    timeout_seconds: float = Field(ge=1, le=30)
    purpose: str = Field(min_length=1, max_length=500)
    expected_effect: str = Field(min_length=1, max_length=500)

    @field_validator("purpose", "expected_effect")
    @classmethod
    def reject_blank_text(cls, value: str) -> str:
        if not value.strip() or "\x00" in value:
            raise ValueError("controlled step text must not be blank or contain null bytes")
        return value

    @model_validator(mode="after")
    def bound_canonical_command(self) -> "ControlledWriteStep":
        if len(self.command.canonical_text) > 4096:
            raise PydanticCustomError(
                "command_too_long", "rendered controlled command exceeds 4096 characters"
            )
        return self


class VerificationAssertion(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    expected_exit_status: int = 0
    stdout_contains: tuple[str, ...] = ()
    stdout_not_contains: tuple[str, ...] = ()
    stderr_contains: tuple[str, ...] = ()
    stderr_not_contains: tuple[str, ...] = ()

    @field_validator(
        "stdout_contains", "stdout_not_contains", "stderr_contains", "stderr_not_contains"
    )
    @classmethod
    def bound_assertions(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(value) > 16 or any(not item or len(item) > 512 for item in value):
            raise ValueError("verification assertions must be non-empty and bounded")
        return value


class VerificationStepBase(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    step_id: str = Field(
        pattern=_ID_PATTERN,
        description=(
            "Globally unique across the entire plan, including write and verification "
            "steps in every batch; for example verify_process_app01."
        ),
    )
    target_id: str = Field(min_length=1, max_length=128)
    purpose: str = Field(min_length=1, max_length=500)
    assertion: VerificationAssertion


class CommandVerificationStep(VerificationStepBase):
    kind: Literal["command"]
    argv: tuple[str, ...] = Field(min_length=1, max_length=32)
    timeout_seconds: float = Field(ge=1, le=15)

    @field_validator("argv")
    @classmethod
    def bound_argv(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not item or len(item) > 2048 or "\x00" in item for item in value):
            raise ValueError("verification argv must be non-empty and bounded")
        return value


class StepResultVerificationStep(VerificationStepBase):
    kind: Literal["step_result"]
    source_step_id: str = Field(pattern=_ID_PATTERN)


VerificationStep = Annotated[
    CommandVerificationStep | StepResultVerificationStep,
    Field(discriminator="kind"),
]


class ExecutionBatchSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    batch_id: str = Field(pattern=_ID_PATTERN)
    target_ids: tuple[str, ...] = Field(min_length=1, max_length=2)
    write_steps: tuple[ControlledWriteStep, ...] = Field(min_length=1, max_length=8)
    verification_steps: tuple[VerificationStep, ...] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def validate_batch(self) -> "ExecutionBatchSpec":
        if len(set(self.target_ids)) != len(self.target_ids):
            raise PydanticCustomError(
                "batch_target_id_not_unique", "batch target_ids must be unique"
            )
        allowed = set(self.target_ids)
        if any(step.target_id not in allowed for step in (*self.write_steps, *self.verification_steps)):
            raise PydanticCustomError(
                "batch_step_target_mismatch",
                "batch steps must reference a target in the same batch",
            )
        for target_id in self.target_ids:
            writes = sum(step.target_id == target_id for step in self.write_steps)
            verifies = sum(step.target_id == target_id for step in self.verification_steps)
            if not 1 <= writes <= 4 or not 1 <= verifies <= 4:
                raise PydanticCustomError(
                    "batch_target_step_count_invalid",
                    "every target requires one to four write and verification steps",
                )
        write_by_id = {step.step_id: step for step in self.write_steps}
        for step in self.verification_steps:
            if not isinstance(step, StepResultVerificationStep):
                continue
            source = write_by_id.get(step.source_step_id)
            if source is None or source.target_id != step.target_id:
                raise PydanticCustomError(
                    "verification_source_invalid",
                    "step-result verification must reference a write step for the same target and batch",
                )
        return self


class ExecuteControlledCommandsInput(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        json_schema_extra={"x-fleetops-invariants": list(PLAN_LEVEL_INVARIANTS)},
    )

    goal: str = Field(min_length=1, max_length=1000)
    summary: str = Field(min_length=1, max_length=2000)
    service_id: str = Field(min_length=1, max_length=128)
    target_ids: tuple[str, ...] = Field(min_length=1, max_length=2)
    expected_impact: str = Field(min_length=1, max_length=1000)
    batches: tuple[ExecutionBatchSpec, ...] = Field(min_length=1, max_length=2)
    additional_stop_conditions: tuple[str, ...] = Field(default=(), max_length=16)

    @model_validator(mode="after")
    def validate_plan(self) -> "ExecuteControlledCommandsInput":
        if len(set(self.target_ids)) != len(self.target_ids):
            raise PydanticCustomError(
                "plan_target_id_not_unique", "target_ids must be unique"
            )
        if len(self.batches[0].target_ids) != 1:
            raise PydanticCustomError(
                "plan_first_batch_not_single_canary",
                "the first batch must contain exactly one canary target",
            )
        batch_ids = tuple(batch.batch_id for batch in self.batches)
        if len(set(batch_ids)) != len(batch_ids):
            raise PydanticCustomError(
                "plan_batch_id_not_unique", "batch_id values must be unique"
            )
        ordered_targets = tuple(target for batch in self.batches for target in batch.target_ids)
        if ordered_targets != self.target_ids or len(set(ordered_targets)) != len(ordered_targets):
            raise PydanticCustomError(
                "plan_target_order_mismatch",
                "ordered batch targets must exactly equal target_ids",
            )
        step_ids = tuple(
            step.step_id
            for batch in self.batches
            for step in (*batch.write_steps, *batch.verification_steps)
        )
        if len(set(step_ids)) != len(step_ids):
            raise PydanticCustomError(
                "plan_step_id_not_unique", "step_id values must be globally unique"
            )
        steps = tuple(
            step
            for batch in self.batches
            for step in (*batch.write_steps, *batch.verification_steps)
        )
        timeout_total = sum(
            step.timeout_seconds
            for step in steps
            if hasattr(step, "timeout_seconds")
        )
        if len(steps) > 12 or timeout_total > 100:
            raise PydanticCustomError(
                "plan_execution_budget_exceeded",
                "controlled plan exceeds the independent execution budget",
            )
        if any(not item.strip() or len(item) > 500 for item in self.additional_stop_conditions):
            raise ValueError("additional stop conditions must be non-empty and bounded")
        return self


class ControlledStepResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    step_id: str
    target_id: str
    stage: Literal["write", "verification"]
    dispatch_status: str
    effect_status: str
    exit_status: int | None
    stdout: str
    stderr: str
    duration_ms: int = Field(ge=0)
    error_code: str | None
    assertion_passed: bool | None


class ExecuteControlledCommandsOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    execution_status: Literal["completed", "stopped", "unknown", "cancelled"]
    completed_target_ids: tuple[str, ...]
    not_started_target_ids: tuple[str, ...]
    stop_reason: str | None
    step_results: tuple[ControlledStepResult, ...]


class ExecuteControlledCommandsTool(FleetOpsTool):
    name = TOOL_NAME
    description = TOOL_DESCRIPTION
    input_model = ExecuteControlledCommandsInput
    output_model = ExecuteControlledCommandsOutput

    def __init__(self, execution: ControlledExecutionService) -> None:
        self._execution = execution

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name,
            description=self.description,
            input_model=self.input_model,
            output_model=self.output_model,
            read_only=False,
            concurrency_safe=False,
            exclusive=True,
            idempotent=False,
            risk=ToolRisk.HIGH,
            timeout_seconds=110,
            effect_kind=ToolEffectKind.WRITE,
            progress_kind=ToolProgressKind.CONTROLLED_EXECUTION,
            convergence_group=ToolConvergenceGroup.CONTROLLED_EXECUTION,
            protocol=CapabilityProtocol.CONTROLLED_SHELL,
            target_kind=ToolTargetKind.HOST_SET,
            operation_family="remote.controlled_shell",
            scope_description="frozen write and verification batches on managed hosts",
            authority_owner="controlled_execution",
            replay_semantics=ReplaySemantics.NON_REPLAYABLE,
            verification_factory=_verification,
            max_attempts=1,
            validation_error_projector=_project_validation_error,
        )

    async def execute(
        self, request: BaseModel, context: ToolExecutionContext
    ) -> ToolHandlerOutput:
        if not isinstance(request, ExecuteControlledCommandsInput):
            raise TypeError("controlled Tool received an invalid request")
        required = (
            context.call_id,
            context.session_id,
            context.session_revision,
            context.prepared_action_id,
            context.prepared_action_hash,
            context.approval_id,
            context.authorization_id,
            context.cancellation,
            context.events,
        )
        if any(item is None for item in required):
            raise ValueError("controlled Tool requires a complete authorization context")
        if request.target_ids != context.target_ids:
            raise ValueError("resolved targets do not match the frozen controlled plan")
        assert context.call_id is not None
        assert context.session_id is not None
        assert context.session_revision is not None
        assert context.prepared_action_id is not None
        assert context.prepared_action_hash is not None
        assert context.approval_id is not None
        assert context.authorization_id is not None
        assert context.cancellation is not None
        assert context.events is not None

        async def emit_event(event_type: str, payload: dict[str, object]) -> object:
            return await context.events.emit(RuntimeEventType(event_type), payload)

        data = await self._execution.execute(
            request,
            ExecutionCorrelation(
                run_id=context.run_id,
                actor_id=context.actor_id,
                environment_id=context.environment_id,
                session_id=context.session_id,
                session_revision=context.session_revision,
                call_id=context.call_id,
                prepared_action_id=context.prepared_action_id,
                prepared_action_hash=context.prepared_action_hash,
                approval_id=context.approval_id,
                authorization_id=context.authorization_id,
                raise_if_cancelled=context.cancellation.raise_if_cancelled,
                emit_event=emit_event,
            ),
        )
        output = ExecuteControlledCommandsOutput.model_validate(data)
        target_results = _target_results(output, request.target_ids)
        return ToolHandlerOutput(
            data=output.model_dump(mode="json"),
            model_text=(
                f"Controlled execution {output.execution_status}; "
                f"completed {len(output.completed_target_ids)} of {len(request.target_ids)} targets."
            ),
            raw_output=json.dumps(output.model_dump(mode="json"), ensure_ascii=False),
            target_results=target_results,
            verification=ToolVerification(
                ("passed" if output.execution_status == "completed" else
                 "unavailable" if output.execution_status == "unknown" else "failed"),
                f"Declared verification execution status={output.execution_status}.",
            ),
        )


def _target_results(
    output: ExecuteControlledCommandsOutput, target_ids: tuple[str, ...]
) -> tuple[TargetResult, ...]:
    results: list[TargetResult] = []
    completed = set(output.completed_target_ids)
    not_started = set(output.not_started_target_ids)
    for target_id in target_ids:
        if target_id in not_started:
            continue
        selected = tuple(item for item in output.step_results if item.target_id == target_id)
        if target_id in completed:
            results.append(TargetResult(target_id, ToolStatus.SUCCESS, {"step_count": len(selected)}))
            continue
        unknown = any(item.effect_status == "unknown" for item in selected)
        code = next((item.error_code for item in reversed(selected) if item.error_code), None)
        results.append(
            TargetResult(
                target_id,
                ToolStatus.FAILED,
                {"step_count": len(selected), "effect_unknown": unknown},
                ToolErrorInfo(
                    code or "controlled_execution_stopped",
                    ToolErrorCategory.REMOTE_EXECUTION,
                    "Controlled execution stopped before this target was verified",
                    "target_verification_completed",
                ),
            )
        )
    return tuple(results)


_PLAN_VALIDATION_GUIDANCE = {
    "plan_target_id_not_unique": (
        "target_ids must be unique across the plan",
        "Remove duplicate top-level targets and assign each target to one batch.",
    ),
    "plan_first_batch_not_single_canary": (
        "the first batch must contain exactly one canary target",
        "Put exactly one target in the first batch and all remaining targets later.",
    ),
    "plan_batch_id_not_unique": (
        "batch_id must be globally unique across the plan",
        "Give every batch a distinct batch_id.",
    ),
    "plan_target_order_mismatch": (
        "ordered batch targets must exactly equal top-level target_ids",
        "List each top-level target once in the same order as the batches.",
    ),
    "plan_step_id_not_unique": (
        "step_id must be globally unique across the entire plan",
        "Give every write and verification step a distinct ID, including different batches.",
    ),
    "plan_execution_budget_exceeded": (
        "the plan exceeds the remote-step or summed-timeout budget",
        "Use at most 12 remote steps and at most 100 seconds of summed step timeouts.",
    ),
    "batch_step_target_mismatch": (
        "each batch step must reference a target in that batch",
        "Move the step to its target batch or correct its target_id.",
    ),
    "batch_target_step_count_invalid": (
        "every target needs one to four write and verification steps",
        "Provide 1..4 write steps and 1..4 verification steps for each target.",
    ),
    "command_executable_not_absolute": (
        "controlled write executable must be an absolute POSIX path",
        "Use the absolute executable path confirmed by successful investigation.",
    ),
    "command_argument_invalid": (
        "controlled write argv contains an invalid item",
        "Provide bounded, non-empty argv elements without null bytes.",
    ),
    "command_too_long": (
        "the runtime-rendered controlled command exceeds the command limit",
        "Reduce the command arguments; do not wrap it in another shell.",
    ),
    "verification_source_invalid": (
        "step-result verification references an unavailable write step",
        "Reference a write step in the same batch and for the same target.",
    ),
}


def _project_validation_error(error: ValidationError) -> tuple[ToolValidationIssue, ...]:
    issues = []
    for item in error.errors(
        include_url=False,
        include_input=False,
        include_context=False,
    ):
        guidance = _PLAN_VALIDATION_GUIDANCE.get(str(item["type"]))
        if guidance is None:
            continue
        message, correction = guidance
        issues.append(
            ToolValidationIssue(
                code=str(item["type"]),
                path=tuple(item["loc"]),
                message=message,
                correction=correction,
            )
        )
    return tuple(issues)


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    if dependencies.controlled_execution is None:
        raise ValueError("controlled execution service is not configured")
    return ExecuteControlledCommandsTool(dependencies.controlled_execution)
