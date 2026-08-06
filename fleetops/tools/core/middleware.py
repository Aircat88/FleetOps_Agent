"""Reusable governance stages composed by the single ToolRuntime entry point."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import hashlib
import json
import time
from typing import Any

from pydantic import BaseModel, ValidationError

from fleetops.agent_runtime.events import JSONValue, RuntimeEventType
from fleetops.agent_runtime.run_context import RunContext
from fleetops.application.ports.audit import AuditEvent, AuditPort, AuditRecord
from fleetops.application.ports.evidence import (
    EvidenceMetadata,
    EvidencePort,
    EvidenceTargetResult,
)
from fleetops.application.ports.redaction import Redactor
from fleetops.application.ports.local_execution import FrozenLocalExecution
from fleetops.tools.core.registry import ToolRegistration
from fleetops.tools.core.types import (
    TargetResult,
    ToolCallIntent,
    ToolDefinition,
    ToolDirective,
    ToolErrorCategory,
    ToolErrorInfo,
    ToolExecutionContext,
    ToolHandlerOutcome,
    ToolHandlerOutput,
    ToolOutcome,
    ToolResult,
    ToolStatus,
    ToolTiming,
    TransportError,
    UserInputRequest,
)
from fleetops.application.services.action_plan_service import (
    ActionPlan,
    ApprovalRecord,
    ApprovalRequest,
    ExecutionAuthorization,
)


def redact_json(value: Any, redactor: Redactor) -> JSONValue:
    if isinstance(value, str):
        return redactor.redact(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, Mapping):
        return {str(key): redact_json(item, redactor) for key, item in value.items()}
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


def _evidence_target_result(item: TargetResult) -> EvidenceTargetResult:
    error = item.error
    return EvidenceTargetResult(
        target_id=item.target_id,
        status=item.status.value,
        data=dict(item.data),
        error=(
            {
                "code": error.code,
                "category": error.category.value,
                "safe_message": error.safe_message,
                "retryable": error.retryable,
            }
            if error is not None
            else None
        ),
    )


class ToolAudit:
    def __init__(self, port: AuditPort) -> None:
        self._port = port

    async def append(
        self,
        event: AuditEvent,
        intent: ToolCallIntent,
        run: RunContext,
        target_ids: tuple[str, ...],
        digest: str,
        *,
        status: str | None = None,
        error_code: str | None = None,
        plan_id: str | None = None,
        action_plan_hash: str | None = None,
        approval_id: str | None = None,
        authorization_id: str | None = None,
    ) -> bool:
        record = AuditRecord(
            event=event,
            occurred_at=datetime.now(timezone.utc),
            run_id=run.run_id,
            call_id=intent.call_id,
            actor_id=run.actor_id,
            environment_id=run.spec.environment_id,
            tool_name=intent.tool_name,
            target_ids=target_ids,
            arguments_digest=digest,
            status=status,
            error_code=error_code,
            plan_id=plan_id,
            action_plan_hash=action_plan_hash,
            approval_id=approval_id,
            authorization_id=authorization_id,
            session_id=run.session_id,
            session_revision=run.session_revision,
        )
        try:
            await self._port.append(record)
            return True
        except asyncio.CancelledError:
            raise
        except Exception:
            return False

    @staticmethod
    def input_digest(value: BaseModel) -> str:
        payload = json.dumps(
            value.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True, slots=True)
class HandlerExecution:
    outcome: ToolHandlerOutcome | None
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
        plan: ActionPlan | None = None,
        approval: ApprovalRecord | None = None,
        authorization: ExecutionAuthorization | None = None,
        local_execution: FrozenLocalExecution | None = None,
    ) -> HandlerExecution:
        async with self._semaphore:
            return await self._execute(
                registration,
                request,
                target_ids,
                run,
                intent=intent,
                plan=plan,
                approval=approval,
                authorization=authorization,
                local_execution=local_execution,
            )

    async def _execute(
        self,
        registration: ToolRegistration,
        request: BaseModel,
        target_ids: tuple[str, ...],
        run: RunContext,
        *,
        intent: ToolCallIntent,
        plan: ActionPlan | None,
        approval: ApprovalRecord | None,
        authorization: ExecutionAuthorization | None,
        local_execution: FrozenLocalExecution | None,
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
                plan_id=plan.plan_id if plan else None,
                action_plan_hash=plan.action_plan_hash if plan else None,
                approval_id=approval.approval_id if approval else None,
                authorization_id=authorization.authorization_id if authorization else None,
                cancellation=run.cancellation,
                events=run.events,
                workspace_root=run.workspace_root,
                local_execution=local_execution,
            )
            try:
                outcome = await asyncio.wait_for(
                    registration.tool.execute(request, context),
                    timeout=definition.timeout_seconds,
                )
                return HandlerExecution(outcome, self._timing(started, attempt), None)
            except asyncio.TimeoutError:
                error = ToolErrorInfo(
                    "tool_timeout",
                    ToolErrorCategory.TIMEOUT,
                    "Tool execution timed out",
                    True,
                )
            except TransportError as exc:
                error = ToolErrorInfo(
                    "transport_error",
                    ToolErrorCategory.TRANSPORT,
                    exc.safe_message,
                    True,
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                error = ToolErrorInfo(
                    "handler_internal_error",
                    ToolErrorCategory.INTERNAL,
                    "Tool handler failed",
                    False,
                )
            if not self._can_retry(definition, attempt, error):
                return HandlerExecution(None, self._timing(started, attempt), error)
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
            and error.retryable
            and error.category in (ToolErrorCategory.TIMEOUT, ToolErrorCategory.TRANSPORT)
            and attempt < definition.max_attempts
        )

    @staticmethod
    def _timing(started: float, attempts: int) -> ToolTiming:
        return ToolTiming(max(0, int((time.monotonic() - started) * 1000)), attempts)


@dataclass(frozen=True, slots=True)
class ProcessedHandlerOutput:
    output: ToolHandlerOutput
    directive: ToolDirective
    directive_payload: BaseModel | None


class OutputProcessor:
    def __init__(self, evidence: EvidencePort, redactor: Redactor) -> None:
        self._evidence = evidence
        self._redactor = redactor

    def validate(
        self,
        outcome: ToolHandlerOutcome,
        definition: ToolDefinition,
        timing: ToolTiming,
    ) -> ProcessedHandlerOutput | ToolOutcome:
        if outcome.directive not in definition.allowed_directives:
            return self._invalid_outcome(timing)
        if outcome.directive is ToolDirective.AWAIT_USER_INPUT:
            if not isinstance(outcome.directive_payload, UserInputRequest):
                return self._invalid_outcome(timing)
        elif outcome.directive is ToolDirective.AWAIT_APPROVAL:
            if not isinstance(outcome.directive_payload, ApprovalRequest):
                return self._invalid_outcome(timing)
        elif outcome.directive_payload is not None:
            return self._invalid_outcome(timing)
        try:
            validated = definition.output_model.model_validate(outcome.output.data)
        except ValidationError:
            return self._failure(
                "output_validation_failed",
                "Tool output failed schema validation",
                timing,
            )
        return ProcessedHandlerOutput(
            replace(outcome.output, data=validated.model_dump(mode="json")),
            outcome.directive,
            outcome.directive_payload,
        )

    async def build_result(
        self,
        intent: ToolCallIntent,
        target_ids: tuple[str, ...],
        output: ToolHandlerOutput,
        timing: ToolTiming,
        run: RunContext,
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
                    False,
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
        evidence_refs: tuple[str, ...] = ()
        raw_output_ref = None
        if raw_output is not None:
            try:
                reference = await self._evidence.save_tool_output(
                    run.run_id,
                    intent.tool_name,
                    target_ids,
                    data,
                    raw_output,
                    tuple(_evidence_target_result(item) for item in target_results),
                    EvidenceMetadata(
                        collected_at=datetime.now(timezone.utc),
                        content_type="application/json",
                        truncated=False,
                    ),
                )
                evidence_refs = (str(reference),)
                raw_output_ref = str(reference)
            except asyncio.CancelledError:
                raise
            except Exception:
                status = ToolStatus.PARTIAL
                error = ToolErrorInfo(
                    "evidence_save_failed",
                    ToolErrorCategory.INTERNAL,
                    "Tool data is available but evidence persistence failed",
                    False,
                )

        common = dict(
            data=data,
            timing=timing,
            target_results=target_results,
            evidence_refs=evidence_refs,
            raw_output_ref=raw_output_ref,
        )
        if status is ToolStatus.SUCCESS:
            return ToolResult.success(summary, **common)
        if status is ToolStatus.PARTIAL:
            return ToolResult.partial(summary, error=error, **common)
        assert error is not None
        return ToolResult(
            status=status,
            summary=summary,
            data=data,
            error=error,
            timing=timing,
            target_results=target_results,
            evidence_refs=evidence_refs,
            raw_output_ref=raw_output_ref,
        )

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
                    False,
                ),
            )
        if not results:
            return (
                ToolStatus.FAILED,
                ToolErrorInfo(
                    "handler_status_missing",
                    ToolErrorCategory.INTERNAL,
                    "Tool handler did not declare an operation status",
                    False,
                ),
            )
        if all(item.status is ToolStatus.SUCCESS for item in results):
            return ToolStatus.SUCCESS, None
        if any(item.status in (ToolStatus.SUCCESS, ToolStatus.PARTIAL) for item in results):
            return (
                ToolStatus.PARTIAL,
                ToolErrorInfo(
                    "partial_targets",
                    ToolErrorCategory.REMOTE_EXECUTION,
                    "Tool completed with partial target results",
                    False,
                ),
            )
        return (
            ToolStatus.FAILED,
            ToolErrorInfo(
                "all_targets_failed",
                ToolErrorCategory.REMOTE_EXECUTION,
                "Tool failed for all targets",
                False,
            ),
        )

    @staticmethod
    def _failure(code: str, message: str, timing: ToolTiming) -> ToolOutcome:
        error = ToolErrorInfo(code, ToolErrorCategory.INTERNAL, message, False)
        return ToolOutcome(
            ToolResult.failed(error, timing=timing),
            ToolDirective.CONTINUE_REASONING,
        )

    def _invalid_outcome(self, timing: ToolTiming) -> ToolOutcome:
        return self._failure(
            "invalid_tool_outcome",
            "Tool returned a directive or payload not allowed by its definition",
            timing,
        )
