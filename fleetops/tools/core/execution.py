"""Tool handler dispatch, retry, output validation, and Artifact persistence."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, replace
import json
import time
from typing import Any

from pydantic import BaseModel, ValidationError

from fleetops.agent_runtime.events import JSONValue, RuntimeEventType
from fleetops.agent_runtime.run_context import RunContext
from fleetops.application.ports.artifact import ArtifactStore, RedactionClass
from fleetops.application.ports.local_execution import FrozenLocalExecution
from fleetops.application.services.prepared_action_service import ExecutionSnapshot
from fleetops.application.ports.redaction import Redactor
from fleetops.tools.core.registry import ToolRegistration
from fleetops.tools.core.types import (
    TargetResult,
    ToolCallIntent,
    ToolDefinition,
    ToolErrorCategory,
    ToolErrorInfo,
    ToolExecutionContext,
    ToolHandlerOutput,
    ToolOutcome,
    ToolResult,
    ToolStatus,
    ToolTiming,
    TransportError,
    RepairOwner,
    RetryPolicy,
)


def redact_json(value: Any, redactor: Redactor) -> JSONValue:
    if isinstance(value, str):
        return redactor.redact(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, Mapping):
        return {
            str(key): redact_json(item, redactor) for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact_json(item, redactor) for item in value]
    raise TypeError("Tool output contains a non-JSON value")


def _redact_target_result(item: TargetResult, redactor: Redactor) -> TargetResult:
    error = item.error
    if error is not None:
        error = replace(error, safe_message=redactor.redact(error.safe_message))
    data = redact_json(item.data, redactor)
    if not isinstance(data, dict):
        raise TypeError("Target result data must be an object")
    return TargetResult(item.target_id, item.status, data, error)


def _artifact_target_result(item: TargetResult) -> dict[str, object]:
    error = item.error
    return {
        "target_id": item.target_id,
        "status": item.status.value,
        "data": dict(item.data),
        "error": (
            {
                "code": error.code,
                "category": error.category.value,
                "safe_message": error.safe_message,
                "failed_precondition": error.failed_precondition,
                "repair_owner": error.repair_owner.value,
                "retry_policy": error.retry_policy.value,
                "required_change": error.required_change,
            }
            if error is not None
            else None
        ),
    }


@dataclass(frozen=True, slots=True)
class HandlerExecution:
    output: ToolHandlerOutput | None
    timing: ToolTiming
    error: ToolErrorInfo | None


class HandlerExecutor:
    def __init__(self, max_concurrent_tools: int) -> None:
        if max_concurrent_tools <= 0:
            raise ValueError("max_concurrent_tools must be positive")
        self._semaphore = asyncio.Semaphore(max_concurrent_tools)

    async def execute(
        self,
        registration: ToolRegistration,
        request: BaseModel,
        target_ids: tuple[str, ...],
        run: RunContext,
        *,
        intent: ToolCallIntent,
        prepared_action_id: str | None = None,
        prepared_action_hash: str | None = None,
        dispatch_token: str | None = None,
        approval_id: str | None = None,
        authorization_id: str | None = None,
        root_user_message_id: str | None = None,
        local_execution: FrozenLocalExecution | None = None,
        execution_snapshot: ExecutionSnapshot | None = None,
    ) -> HandlerExecution:
        async with self._semaphore:
            return await self._execute(
                registration,
                request,
                target_ids,
                run,
                intent=intent,
                prepared_action_id=prepared_action_id,
                prepared_action_hash=prepared_action_hash,
                dispatch_token=dispatch_token,
                approval_id=approval_id,
                authorization_id=authorization_id,
                root_user_message_id=root_user_message_id,
                local_execution=local_execution,
                execution_snapshot=execution_snapshot,
            )

    async def _execute(
        self,
        registration: ToolRegistration,
        request: BaseModel,
        target_ids: tuple[str, ...],
        run: RunContext,
        *,
        intent: ToolCallIntent,
        prepared_action_id: str | None,
        prepared_action_hash: str | None,
        dispatch_token: str | None,
        approval_id: str | None,
        authorization_id: str | None,
        root_user_message_id: str | None,
        local_execution: FrozenLocalExecution | None,
        execution_snapshot: ExecutionSnapshot | None,
    ) -> HandlerExecution:
        definition = registration.definition
        started = time.monotonic()
        for attempt in range(1, definition.max_attempts + 1):
            await run.events.emit(
                RuntimeEventType.TOOL_STARTED,
                {
                    "tool_name": definition.name,
                    "target_ids": list(target_ids),
                    "attempt": attempt,
                },
            )
            context = ToolExecutionContext(
                run_id=run.run_id,
                actor_id=run.actor_id,
                environment_id=run.spec.environment_id,
                target_ids=target_ids,
                attempt=attempt,
                call_id=intent.call_id,
                session_id=run.session_id,
                session_revision=run.session_revision,
                root_user_message_id=root_user_message_id,
                prepared_action_id=prepared_action_id,
                prepared_action_hash=prepared_action_hash,
                dispatch_token=dispatch_token,
                approval_id=approval_id,
                authorization_id=authorization_id,
                cancellation=run.cancellation,
                events=run.events,
                workspace_root=run.workspace_root,
                local_execution=local_execution,
                execution_snapshot=execution_snapshot,
                project_access=run.project_access,
                disabled_plugin_ids=run.disabled_plugin_ids,
            )
            try:
                output = await asyncio.wait_for(
                    registration.tool.execute(request, context),
                    timeout=definition.timeout_seconds,
                )
                return HandlerExecution(
                    output, self._timing(started, attempt), None
                )
            except asyncio.TimeoutError:
                error = ToolErrorInfo(
                    "tool_timeout",
                    ToolErrorCategory.TIMEOUT,
                    "Tool execution timed out",
                    failed_precondition="adapter_response_deadline",
                    repair_owner=RepairOwner.RUNTIME,
                    retry_policy=RetryPolicy.RUNTIME_BOUNDED,
                    required_change="Runtime retry budget must remain and dispatch must be replay-safe.",
                )
            except TransportError as exc:
                error = ToolErrorInfo(
                    "transport_error",
                    ToolErrorCategory.TRANSPORT,
                    exc.safe_message,
                    failed_precondition="transport_unavailable",
                    repair_owner=RepairOwner.RUNTIME,
                    retry_policy=RetryPolicy.RUNTIME_BOUNDED,
                    required_change="Transport availability must change before retrying.",
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                error = ToolErrorInfo(
                    "tool_handler_unexpected_exception",
                    ToolErrorCategory.INTERNAL,
                    "Tool handler failed unexpectedly",
                    failed_precondition="handler_contract_exception",
                    repair_owner=RepairOwner.RUNTIME,
                    retry_policy=RetryPolicy.NEVER,
                    required_change="Inspect the correlated runtime exception before retrying.",
                    correlation_id=f"{intent.call_id}:{type(exc).__name__}",
                )
            if not self._can_retry(definition, attempt, error):
                return HandlerExecution(
                    None, self._timing(started, attempt), error
                )
            await asyncio.sleep(0.2 if attempt == 1 else 0.5)
        raise AssertionError("unreachable Tool retry state")

    @staticmethod
    def _can_retry(
        definition: ToolDefinition,
        attempt: int,
        error: ToolErrorInfo,
    ) -> bool:
        return (
            definition.read_only
            and definition.idempotent
            and error.retry_policy is RetryPolicy.RUNTIME_BOUNDED
            and error.category
            in (ToolErrorCategory.TIMEOUT, ToolErrorCategory.TRANSPORT)
            and attempt < definition.max_attempts
        )

    @staticmethod
    def _timing(started: float, attempts: int) -> ToolTiming:
        duration = max(0, int((time.monotonic() - started) * 1000))
        return ToolTiming(duration, attempts)


@dataclass(frozen=True, slots=True)
class ProcessedHandlerOutput:
    output: ToolHandlerOutput


class OutputProcessor:
    def __init__(
        self, artifacts: ArtifactStore, redactor: Redactor, *, max_inline_bytes: int = 16 * 1024
    ) -> None:
        self._artifacts = artifacts
        self._redactor = redactor
        self._max_inline_bytes = max_inline_bytes

    def validate(
        self,
        output: ToolHandlerOutput,
        definition: ToolDefinition,
        timing: ToolTiming,
    ) -> ProcessedHandlerOutput | ToolOutcome:
        try:
            validated = definition.output_model.model_validate(output.data)
        except ValidationError:
            return self._failure(
                "output_validation_failed",
                "Tool output failed schema validation",
                timing,
            )
        return ProcessedHandlerOutput(
            replace(output, data=validated.model_dump(mode="json")),
        )

    async def build_result(
        self,
        intent: ToolCallIntent,
        target_ids: tuple[str, ...],
        output: ToolHandlerOutput,
        timing: ToolTiming,
        run: RunContext,
        definition: ToolDefinition | None = None,
        normalized_arguments: Mapping[str, Any] | None = None,
    ) -> ToolResult:
        try:
            data = redact_json(output.data, self._redactor)
            if not isinstance(data, dict):
                raise TypeError
            target_results = tuple(
                _redact_target_result(item, self._redactor)
                for item in output.target_results
            )
            summary = self._redactor.redact(output.model_text)
            raw_output = (
                self._redactor.redact(output.raw_output)
                if output.raw_output is not None
                else None
            )
        except Exception:
            return ToolResult.failed(
                ToolErrorInfo(
                    "output_not_json_safe",
                    ToolErrorCategory.INTERNAL,
                    "Tool output could not be normalized safely",
                    failed_precondition="json_safe_output",
                    repair_owner=RepairOwner.RUNTIME,
                    retry_policy=RetryPolicy.NEVER,
                    required_change="Handler output must become JSON-safe.",
                ),
                timing=timing,
            )

        declared_error = output.error
        if declared_error is not None:
            declared_error = replace(
                declared_error,
                safe_message=self._redactor.redact(declared_error.safe_message),
            )
        status, error = self._aggregate(
            target_results, output.status, declared_error
        )
        envelope = json.dumps(
            {
                "schema_version": 1,
                "tool_name": intent.tool_name,
                "target_ids": target_ids,
                "data": data,
                "raw_output": raw_output,
                "target_results": tuple(
                    _artifact_target_result(item) for item in target_results
                ),
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        artifact_refs: tuple[str, ...] = ()
        truncated = len(envelope) > self._max_inline_bytes
        if raw_output is not None or truncated:
            try:
                artifact = await self._artifacts.write(
                    envelope,
                    session_id=run.session_id or run.run_id,
                    run_id=run.run_id,
                    tool_call_part_id=None,
                    media_type="application/json",
                    redaction_class=RedactionClass.SANITIZED,
                )
                artifact_refs = (f"artifact://{artifact.artifact_id}",)
            except asyncio.CancelledError:
                raise
            except Exception:
                status = ToolStatus.PARTIAL
                error = ToolErrorInfo(
                    "artifact_save_failed",
                    ToolErrorCategory.INTERNAL,
                    "Tool data is available but Artifact persistence failed",
                    failed_precondition="artifact_persistence",
                    repair_owner=RepairOwner.RUNTIME,
                    retry_policy=RetryPolicy.AFTER_FACT_CHANGE,
                    required_change="Artifact storage availability must change.",
                )
        if truncated:
            excerpt_size = max(0, min(2048, self._max_inline_bytes // 4))
            serialized = envelope.decode("utf-8")
            data = {
                "truncated": True,
                "original_bytes": len(envelope),
                "original_lines": envelope.count(b"\n") + 1,
                "preview": (
                    f"{serialized[:excerpt_size]}\n...\n{serialized[-excerpt_size:]}"
                    if excerpt_size else ""
                ),
            }

        common = dict(
            data=data,
            timing=timing,
            target_results=target_results,
            artifact_refs=artifact_refs,
            truncated=truncated,
        )
        if status is ToolStatus.SUCCESS:
            result = ToolResult.success(summary, **common)
        elif status is ToolStatus.PARTIAL:
            result = ToolResult.partial(summary, error=error, **common)
        else:
            assert error is not None
            result = ToolResult(
                status=status,
                summary=summary,
                data=data,
                error=error,
                timing=timing,
                target_results=target_results,
                artifact_refs=artifact_refs,
                truncated=truncated,
            )
        if definition is None or definition.presentation_projector is None:
            return result
        try:
            presentation = definition.presentation_projector(normalized_arguments or {}, result)
        except Exception:
            return result
        return replace(result, presentation=presentation)

    @staticmethod
    def _aggregate(
        results: tuple[TargetResult, ...],
        declared_status: ToolStatus | None,
        declared_error: ToolErrorInfo | None,
    ) -> tuple[ToolStatus, ToolErrorInfo | None]:
        if declared_status is not None:
            if declared_status in {ToolStatus.SUCCESS, ToolStatus.PARTIAL}:
                return declared_status, declared_error
            if declared_error is not None:
                return declared_status, declared_error
            return (
                ToolStatus.FAILED,
                ToolErrorInfo(
                    "handler_error_missing",
                    ToolErrorCategory.INTERNAL,
                    "Tool handler failed without a typed error",
                    failed_precondition="typed_handler_error",
                    repair_owner=RepairOwner.RUNTIME,
                    retry_policy=RetryPolicy.NEVER,
                    required_change="Handler must return a structured failure.",
                ),
            )
        if not results:
            return (
                ToolStatus.FAILED,
                ToolErrorInfo(
                    "handler_status_missing",
                    ToolErrorCategory.INTERNAL,
                    "Tool handler did not declare an operation status",
                    failed_precondition="handler_status",
                    repair_owner=RepairOwner.RUNTIME,
                    retry_policy=RetryPolicy.NEVER,
                    required_change="Handler must declare an operation status.",
                ),
            )
        if all(item.status is ToolStatus.SUCCESS for item in results):
            return ToolStatus.SUCCESS, None
        if any(
            item.status in (ToolStatus.SUCCESS, ToolStatus.PARTIAL)
            for item in results
        ):
            return (
                ToolStatus.PARTIAL,
                ToolErrorInfo(
                    "partial_targets",
                    ToolErrorCategory.REMOTE_EXECUTION,
                    "Tool completed with partial target results",
                    failed_precondition="target_success",
                    repair_owner=RepairOwner.MODEL,
                    retry_policy=RetryPolicy.AFTER_FACT_CHANGE,
                    required_change="Target facts must change before retrying failed targets.",
                ),
            )
        return (
            ToolStatus.FAILED,
            ToolErrorInfo(
                "all_targets_failed",
                ToolErrorCategory.REMOTE_EXECUTION,
                "Tool failed for all targets",
                "at_least_one_target_succeeded",
            ),
        )

    @staticmethod
    def _failure(code: str, message: str, timing: ToolTiming) -> ToolOutcome:
        error = ToolErrorInfo(
            code, ToolErrorCategory.INTERNAL, message,
            failed_precondition=code,
            repair_owner=RepairOwner.RUNTIME,
            retry_policy=RetryPolicy.NEVER,
            required_change="Correct the runtime contract before retrying.",
        )
        return ToolOutcome(ToolResult.failed(error, timing=timing))

    def _invalid_outcome(self, timing: ToolTiming) -> ToolOutcome:
        return self._failure(
            "invalid_tool_outcome",
            "Tool returned an invalid output",
            timing,
        )
