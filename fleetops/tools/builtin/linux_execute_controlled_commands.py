"""Approval-gated execution of complete model-generated controlled Shell plans."""

from __future__ import annotations

import json
from pathlib import PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from fleetops.application.ports.policy import CapabilityProtocol
from fleetops.application.services.controlled_execution_service import (
    ControlledExecutionService,
)
from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.types import (
    TargetResult,
    ToolDefinition,
    ToolDirective,
    ToolErrorCategory,
    ToolErrorInfo,
    ToolExecutionContext,
    ToolHandlerOutcome,
    ToolHandlerOutput,
    ToolRisk,
    ToolStatus,
    ToolTargetKind,
)


TOOL_NAME = "linux_execute_controlled_commands"
TOOL_DESCRIPTION = (
    "Submit one complete, approval-gated Shell change plan for exact trusted demo host "
    "IDs. Investigate inventory and deployment facts first. Include every write command, "
    "an absolute working directory, a single-target first canary batch, all later targets, "
    "and structured argv verification with assertions. Commands are limited to the governed "
    "Bash subset and are frozen before approval; approval never permits changing them. This "
    "Tool is only for an explicit user-requested test-environment change and must be called "
    "alone. It does not reveal which concrete service-manager commands Policy permits."
)

_ID_PATTERN = r"^[a-z][a-z0-9_-]{0,63}$"


class ControlledWriteStep(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    step_id: str = Field(pattern=_ID_PATTERN)
    target_id: str = Field(min_length=1, max_length=128)
    shell_dialect: Literal["bash"] = "bash"
    command_text: str = Field(min_length=1, max_length=4096)
    working_directory: str = Field(min_length=1, max_length=2048)
    timeout_seconds: float = Field(ge=1, le=30)
    purpose: str = Field(min_length=1, max_length=500)
    expected_effect: str = Field(min_length=1, max_length=500)

    @field_validator("command_text", "purpose", "expected_effect")
    @classmethod
    def reject_blank_text(cls, value: str) -> str:
        if not value.strip() or "\x00" in value:
            raise ValueError("controlled step text must not be blank or contain null bytes")
        return value

    @field_validator("working_directory")
    @classmethod
    def require_absolute_posix_path(cls, value: str) -> str:
        if "\x00" in value or not PurePosixPath(value).is_absolute():
            raise ValueError("working_directory must be an absolute POSIX path")
        return value


class VerificationAssertion(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    expected_exit_status: int = 0
    stdout_contains: tuple[str, ...] = ()
    stdout_not_contains: tuple[str, ...] = ()

    @field_validator("stdout_contains", "stdout_not_contains")
    @classmethod
    def bound_assertions(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(value) > 16 or any(not item or len(item) > 512 for item in value):
            raise ValueError("verification assertions must be non-empty and bounded")
        return value


class VerificationStep(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    step_id: str = Field(pattern=_ID_PATTERN)
    target_id: str = Field(min_length=1, max_length=128)
    argv: tuple[str, ...] = Field(min_length=1, max_length=32)
    timeout_seconds: float = Field(ge=1, le=15)
    purpose: str = Field(min_length=1, max_length=500)
    assertion: VerificationAssertion

    @field_validator("argv")
    @classmethod
    def bound_argv(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not item or len(item) > 2048 or "\x00" in item for item in value):
            raise ValueError("verification argv must be non-empty and bounded")
        return value


class ExecutionBatchSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    batch_id: str = Field(pattern=_ID_PATTERN)
    target_ids: tuple[str, ...] = Field(min_length=1, max_length=2)
    write_steps: tuple[ControlledWriteStep, ...] = Field(min_length=1, max_length=8)
    verification_steps: tuple[VerificationStep, ...] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def validate_batch(self) -> "ExecutionBatchSpec":
        if len(set(self.target_ids)) != len(self.target_ids):
            raise ValueError("batch target_ids must be unique")
        allowed = set(self.target_ids)
        if any(step.target_id not in allowed for step in (*self.write_steps, *self.verification_steps)):
            raise ValueError("batch steps must reference a target in the same batch")
        for target_id in self.target_ids:
            writes = sum(step.target_id == target_id for step in self.write_steps)
            verifies = sum(step.target_id == target_id for step in self.verification_steps)
            if not 1 <= writes <= 4 or not 1 <= verifies <= 4:
                raise ValueError("every target requires one to four write and verification steps")
        return self


class ExecuteControlledCommandsInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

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
            raise ValueError("target_ids must be unique")
        if len(self.batches[0].target_ids) != 1:
            raise ValueError("the first batch must contain exactly one canary target")
        batch_ids = tuple(batch.batch_id for batch in self.batches)
        if len(set(batch_ids)) != len(batch_ids):
            raise ValueError("batch_id values must be unique")
        ordered_targets = tuple(target for batch in self.batches for target in batch.target_ids)
        if ordered_targets != self.target_ids or len(set(ordered_targets)) != len(ordered_targets):
            raise ValueError("ordered batch targets must exactly equal target_ids")
        step_ids = tuple(
            step.step_id
            for batch in self.batches
            for step in (*batch.write_steps, *batch.verification_steps)
        )
        if len(set(step_ids)) != len(step_ids):
            raise ValueError("step_id values must be unique")
        steps = tuple(
            step
            for batch in self.batches
            for step in (*batch.write_steps, *batch.verification_steps)
        )
        if len(steps) > 12 or sum(step.timeout_seconds for step in steps) > 100:
            raise ValueError("controlled plan exceeds the independent execution budget")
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
            protocol=CapabilityProtocol.CONTROLLED_SHELL,
            target_kind=ToolTargetKind.HOST_SET,
            allowed_directives=frozenset(
                {ToolDirective.CONTINUE_REASONING, ToolDirective.AWAIT_APPROVAL}
            ),
            max_attempts=1,
        )

    async def execute(
        self, request: BaseModel, context: ToolExecutionContext
    ) -> ToolHandlerOutcome:
        if not isinstance(request, ExecuteControlledCommandsInput):
            raise TypeError("controlled Tool received an invalid request")
        required = (
            context.call_id,
            context.session_id,
            context.session_revision,
            context.plan_id,
            context.action_plan_hash,
            context.approval_id,
            context.authorization_id,
            context.cancellation,
            context.events,
        )
        if any(item is None for item in required):
            raise ValueError("controlled Tool requires a complete authorization context")
        if request.target_ids != context.target_ids:
            raise ValueError("resolved targets do not match the frozen controlled plan")
        data = await self._execution.execute(request, context)
        output = ExecuteControlledCommandsOutput.model_validate(data)
        target_results = _target_results(output, request.target_ids)
        return ToolHandlerOutcome(
            ToolHandlerOutput(
                data=output.model_dump(mode="json"),
                model_text=(
                    f"Controlled execution {output.execution_status}; "
                    f"completed {len(output.completed_target_ids)} of {len(request.target_ids)} targets."
                ),
                raw_output=json.dumps(output.model_dump(mode="json"), ensure_ascii=False),
                target_results=target_results,
            ),
            ToolDirective.CONTINUE_REASONING,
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
                    False,
                ),
            )
        )
    return tuple(results)


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    if dependencies.controlled_execution is None:
        raise ValueError("controlled execution service is not configured")
    return ExecuteControlledCommandsTool(dependencies.controlled_execution)
