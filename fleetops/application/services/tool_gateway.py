"""Mandatory Tool governance pipeline and the product ToolInvoker."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
from typing import Any

from pydantic import ValidationError

from fleetops.agent_runtime.events import JSONValue, RuntimeEventType
from fleetops.agent_runtime.run_context import RunContext
from fleetops.agent_runtime.tools.catalog import ToolCatalog
from fleetops.agent_runtime.tools.types import (
    TargetResult,
    ToolCallIntent,
    ToolErrorCategory,
    ToolErrorInfo,
    ToolExecutionRequest,
    ToolResult,
    ToolStatus,
    ToolTiming,
)
from fleetops.application.ports.audit import AuditEvent, AuditPort, AuditRecord
from fleetops.application.ports.evidence import EvidenceMetadata, EvidencePort
from fleetops.application.ports.policy import (
    PolicyDisposition,
    PolicyEvaluator,
)
from fleetops.application.ports.redaction import Redactor
from fleetops.application.ports.target_resolver import (
    TargetResolutionError,
    TargetResolver,
)
from fleetops.application.services.tool_executor import (
    ToolExecutionOutcome,
    ToolExecutionStatus,
    ToolExecutor,
)


def _redact_json(value: Any, redactor: Redactor) -> JSONValue:
    if isinstance(value, str):
        return redactor.redact(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, Mapping):
        return {str(key): _redact_json(item, redactor) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_json(item, redactor) for item in value]
    raise TypeError("Tool output contains a non-JSON value")


def _redact_target_result(item: TargetResult, redactor: Redactor) -> TargetResult:
    error = item.error
    if error is not None:
        error = replace(error, safe_message=redactor.redact(error.safe_message))
    data = _redact_json(item.data, redactor)
    assert isinstance(data, dict)
    return TargetResult(
        target_id=item.target_id,
        status=item.status,
        data=data,
        error=error,
    )


class ToolGateway:
    def __init__(
        self,
        catalog: ToolCatalog,
        executor: ToolExecutor,
        policy: PolicyEvaluator,
        targets: TargetResolver,
        audit: AuditPort,
        evidence: EvidencePort,
        redactor: Redactor,
    ) -> None:
        self._catalog = catalog
        self._executor = executor
        self._policy = policy
        self._targets = targets
        self._audit = audit
        self._evidence = evidence
        self._redactor = redactor

    async def invoke(
        self, intent: ToolCallIntent, context: RunContext
    ) -> ToolResult:
        run = context
        run.cancellation.raise_if_cancelled()
        run.budget.check_wall_time()
        run.budget.consume_tool_call()
        await run.events.emit(
            RuntimeEventType.TOOL_PROPOSED,
            {
                "call_id": intent.call_id,
                "tool_name": intent.tool_name,
                "requested_by_model": intent.requested_by_model,
            },
        )

        if intent.tool_name not in run.spec.tool_names:
            return await self._finish_early(
                intent,
                run,
                ToolErrorInfo(
                    "tool_not_visible",
                    ToolErrorCategory.PERMISSION,
                    "Tool is not visible in this run",
                    False,
                ),
            )
        definition = self._catalog.get_definition(intent.tool_name)
        if definition is None:
            return await self._finish_early(
                intent,
                run,
                ToolErrorInfo(
                    "tool_not_found",
                    ToolErrorCategory.VALIDATION,
                    "Tool definition was not found",
                    False,
                ),
            )
        try:
            arguments = json.loads(intent.arguments_json)
            if not isinstance(arguments, dict):
                raise ValueError("arguments must be a JSON object")
            validated_input = definition.input_model.model_validate(arguments)
        except (json.JSONDecodeError, ValidationError, ValueError, TypeError):
            return await self._finish_early(
                intent,
                run,
                ToolErrorInfo(
                    "invalid_arguments",
                    ToolErrorCategory.VALIDATION,
                    "Tool arguments failed validation",
                    False,
                ),
            )
        try:
            target_ids = await self._targets.resolve(definition, validated_input, run)
            if not target_ids:
                raise TargetResolutionError("Tool target set is empty")
            if any(not item for item in target_ids) or len(set(target_ids)) != len(
                target_ids
            ):
                raise TargetResolutionError("Tool targets are not stable and unique")
        except TargetResolutionError as exc:
            return await self._finish_early(
                intent,
                run,
                ToolErrorInfo(
                    "target_not_allowed",
                    ToolErrorCategory.PERMISSION,
                    exc.safe_message,
                    False,
                ),
            )

        digest = self._arguments_digest(validated_input)
        proposed = self._audit_record(
            AuditEvent.PROPOSED, intent, run, target_ids, digest
        )
        if not await self._append_audit(proposed):
            return await self._finish_early(
                intent,
                run,
                ToolErrorInfo(
                    "audit_proposed_failed",
                    ToolErrorCategory.INTERNAL,
                    "Mandatory audit write failed",
                    False,
                ),
            )

        try:
            decision = await self._policy.evaluate(
                run.actor_id,
                run.spec.environment_id,
                definition,
                target_ids,
                validated_input,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            error = ToolErrorInfo(
                "policy_evaluation_failed",
                ToolErrorCategory.INTERNAL,
                "Tool policy evaluation failed closed",
                False,
            )
            await self._append_audit(
                self._audit_record(
                    AuditEvent.FAILED,
                    intent,
                    run,
                    target_ids,
                    digest,
                    status=ToolStatus.FAILED.value,
                    error_code=error.code,
                )
            )
            return await self._finish_early(intent, run, error)
        disposition = decision.disposition
        error_code = decision.reason_code
        safe_reason = decision.safe_reason
        if not definition.read_only and disposition is PolicyDisposition.ALLOW:
            disposition = PolicyDisposition.REQUIRE_APPROVAL
            error_code = "approval_required"
            safe_reason = "Write tools require approval and are disabled in this runtime"
        if disposition is not PolicyDisposition.ALLOW:
            code = (
                "approval_required"
                if disposition is PolicyDisposition.REQUIRE_APPROVAL
                else error_code
            )
            error = ToolErrorInfo(
                code,
                ToolErrorCategory.PERMISSION,
                self._redactor.redact(safe_reason),
                False,
            )
            denied = self._audit_record(
                AuditEvent.DENIED,
                intent,
                run,
                target_ids,
                digest,
                status=ToolStatus.DENIED.value,
                error_code=code,
            )
            if not await self._append_audit(denied):
                error = ToolErrorInfo(
                    "audit_denied_failed",
                    ToolErrorCategory.INTERNAL,
                    "Mandatory audit write failed",
                    False,
                )
                return await self._finish_early(intent, run, error)
            await run.events.emit(
                RuntimeEventType.TOOL_DENIED,
                {"call_id": intent.call_id, "tool_name": intent.tool_name, "code": code},
            )
            return ToolResult.denied(error)

        started_record = self._audit_record(
            AuditEvent.STARTED, intent, run, target_ids, digest
        )
        if not await self._append_audit(started_record):
            return await self._finish_early(
                intent,
                run,
                ToolErrorInfo(
                    "audit_started_failed",
                    ToolErrorCategory.INTERNAL,
                    "Mandatory audit write failed before execution",
                    False,
                ),
            )

        execution_request = ToolExecutionRequest(
            intent=intent,
            definition=definition,
            input=validated_input,
            target_ids=target_ids,
        )
        outcome = await self._executor.execute(execution_request, run)
        result = await self._to_result(
            intent, run, target_ids, digest, definition.read_only, outcome
        )
        return result

    async def _to_result(
        self,
        intent: ToolCallIntent,
        run: RunContext,
        target_ids: tuple[str, ...],
        digest: str,
        read_only: bool,
        outcome: ToolExecutionOutcome,
    ) -> ToolResult:
        if outcome.status is ToolExecutionStatus.FAILED:
            assert outcome.error is not None
            error = replace(
                outcome.error,
                safe_message=self._redactor.redact(outcome.error.safe_message),
            )
            result = ToolResult.failed(error, timing=outcome.timing)
        else:
            assert outcome.output is not None
            try:
                sanitized = _redact_json(outcome.output.data, self._redactor)
                assert isinstance(sanitized, dict)
                sanitized_raw = (
                    self._redactor.redact(outcome.output.raw_output)
                    if outcome.output.raw_output is not None
                    else None
                )
                sanitized_targets = tuple(
                    _redact_target_result(item, self._redactor)
                    for item in outcome.output.target_results
                )
                summary = self._redactor.redact(outcome.output.model_text)
            except Exception:
                error = ToolErrorInfo(
                    "output_not_json_safe",
                    ToolErrorCategory.INTERNAL,
                    "Tool output could not be normalized safely",
                    False,
                )
                result = ToolResult.failed(error, timing=outcome.timing)
            else:
                try:
                    evidence_ref = await self._evidence.save_tool_output(
                        run.run_id,
                        intent.tool_name,
                        target_ids,
                        sanitized,
                        sanitized_raw,
                        sanitized_targets,
                        EvidenceMetadata(
                            collected_at=datetime.now(timezone.utc),
                            content_type="application/json",
                            truncated=False,
                        ),
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:
                    if read_only:
                        result = ToolResult.partial(
                            summary,
                            data=sanitized,
                            error=ToolErrorInfo(
                                "evidence_save_failed",
                                ToolErrorCategory.INTERNAL,
                                "Tool data is available but evidence persistence failed",
                                False,
                            ),
                            timing=outcome.timing,
                            target_results=sanitized_targets,
                        )
                    else:
                        result = ToolResult.failed(
                            ToolErrorInfo(
                                "evidence_save_failed",
                                ToolErrorCategory.INTERNAL,
                                "Evidence persistence failed",
                                False,
                            ),
                            timing=outcome.timing,
                        )
                else:
                    common = {
                        "data": sanitized,
                        "timing": outcome.timing,
                        "target_results": sanitized_targets,
                        "evidence_refs": (str(evidence_ref),),
                        "raw_output_ref": str(evidence_ref) if sanitized_raw is not None else None,
                    }
                    if outcome.status is ToolExecutionStatus.PARTIAL:
                        result = ToolResult.partial(
                            summary,
                            error=outcome.error,
                            **common,
                        )
                    else:
                        result = ToolResult.success(summary, **common)

        audit_event = (
            AuditEvent.COMPLETED
            if result.status in (ToolStatus.SUCCESS, ToolStatus.PARTIAL)
            else AuditEvent.FAILED
        )
        outcome_record = self._audit_record(
            audit_event,
            intent,
            run,
            target_ids,
            digest,
            status=result.status.value,
            error_code=result.error.code if result.error else None,
        )
        if not await self._append_audit(outcome_record) and result.status in (
            ToolStatus.SUCCESS,
            ToolStatus.PARTIAL,
        ):
            result = ToolResult.partial(
                result.summary,
                data=result.data,
                error=ToolErrorInfo(
                    "audit_outcome_failed",
                    ToolErrorCategory.INTERNAL,
                    "Tool completed but outcome audit failed",
                    False,
                ),
                timing=result.timing,
                target_results=result.target_results,
                evidence_refs=result.evidence_refs,
                raw_output_ref=result.raw_output_ref,
                truncated=result.truncated,
            )
        await run.events.emit(
            RuntimeEventType.TOOL_COMPLETED,
            {
                "call_id": intent.call_id,
                "tool_name": intent.tool_name,
                "status": result.status.value,
                "error_code": result.error.code if result.error else None,
                "evidence_refs": list(result.evidence_refs),
            },
        )
        return result

    async def _finish_early(
        self, intent: ToolCallIntent, run: RunContext, error: ToolErrorInfo
    ) -> ToolResult:
        sanitized = replace(
            error, safe_message=self._redactor.redact(error.safe_message)
        )
        event_type = (
            RuntimeEventType.TOOL_DENIED
            if sanitized.category is ToolErrorCategory.PERMISSION
            else RuntimeEventType.TOOL_COMPLETED
        )
        await run.events.emit(
            event_type,
            {
                "call_id": intent.call_id,
                "tool_name": intent.tool_name,
                "status": (
                    ToolStatus.DENIED.value
                    if sanitized.category is ToolErrorCategory.PERMISSION
                    else ToolStatus.FAILED.value
                ),
                "error_code": sanitized.code,
            },
        )
        if sanitized.category is ToolErrorCategory.PERMISSION:
            return ToolResult.denied(sanitized)
        return ToolResult.failed(sanitized)

    @staticmethod
    def _arguments_digest(validated_input) -> str:
        payload = json.dumps(
            validated_input.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    @staticmethod
    def _audit_record(
        event: AuditEvent,
        intent: ToolCallIntent,
        run: RunContext,
        target_ids: tuple[str, ...],
        digest: str,
        *,
        status: str | None = None,
        error_code: str | None = None,
    ) -> AuditRecord:
        return AuditRecord(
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
        )

    async def _append_audit(self, record: AuditRecord) -> bool:
        try:
            await self._audit.append(record)
            return True
        except asyncio.CancelledError:
            raise
        except Exception:
            return False
