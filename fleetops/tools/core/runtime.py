"""Single governed lifecycle for every model-visible FleetOps Tool."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import json

from pydantic import BaseModel, ValidationError

from fleetops.agent_runtime.events import RuntimeEventType
from fleetops.agent_runtime.run_context import RunContext
from fleetops.application.ports.audit import AuditEvent, AuditPort
from fleetops.application.ports.evidence import EvidencePort
from fleetops.application.ports.policy import PolicyDisposition, PolicyEvaluator
from fleetops.application.ports.redaction import Redactor
from fleetops.application.ports.target_resolver import TargetResolutionError, TargetResolver
from fleetops.tools.core.middleware import (
    HandlerExecutor,
    OutputProcessor,
    ProcessedHandlerOutput,
    ToolAudit,
)
from fleetops.tools.core.registry import ToolRegistration, ToolRegistry
from fleetops.tools.core.types import (
    ToolCallIntent,
    ToolDefinition,
    ToolDirective,
    ToolErrorCategory,
    ToolErrorInfo,
    ToolOutcome,
    ToolResult,
    ToolStatus,
    ToolTargetKind,
)


@dataclass(frozen=True, slots=True)
class _PreparedCall:
    intent: ToolCallIntent
    registration: ToolRegistration
    input: BaseModel


class ToolRuntime:
    """Resolve, validate and compose governance stages for a complete Tool batch."""

    def __init__(
        self,
        registry: ToolRegistry,
        policy: PolicyEvaluator,
        targets: TargetResolver,
        audit: AuditPort,
        evidence: EvidencePort,
        redactor: Redactor,
        *,
        environment_id: str,
        max_concurrent_tools: int,
    ) -> None:
        if not registry.frozen:
            raise ValueError("Tool registry must be frozen")
        self._registry = registry
        self._policy = policy
        self._targets = targets
        self._redactor = redactor
        self._environment_id = environment_id
        self._audit = ToolAudit(audit)
        self._executor = HandlerExecutor(max_concurrent_tools)
        self._outputs = OutputProcessor(evidence, redactor)

    async def invoke_many(
        self,
        intents: tuple[ToolCallIntent, ...],
        context: RunContext,
    ) -> tuple[ToolOutcome, ...]:
        """Invoke one fully preflighted model batch; no single-call bypass exists."""

        if not intents:
            return ()
        prepared: tuple[_PreparedCall | ToolOutcome, ...] = tuple(
            self._prepare(intent, context) for intent in intents
        )
        resolved = tuple(
            self._registry.resolve(intent.tool_name)
            for intent in intents
            if intent.tool_name in context.spec.tool_names
        )
        if len({intent.call_id for intent in intents}) != len(intents):
            return await self._reject_batch(
                intents,
                context,
                "duplicate_tool_call_id",
                "Tool call IDs must be unique within one response",
            )
        if (
            any(item is not None and item.definition.may_suspend for item in resolved)
            and len(intents) != 1
        ):
            return await self._reject_batch(
                intents,
                context,
                "mixed_suspending_and_regular_tools",
                "A Tool that may suspend the turn must be called alone",
            )

        outcomes = []
        for intent, item in zip(intents, prepared, strict=True):
            if isinstance(item, ToolOutcome):
                await self._record_preflight_failure(intent, context, item.result)
                outcomes.append(item)
            else:
                outcomes.append(await self._invoke(item, context))
        return tuple(outcomes)

    def _prepare(
        self,
        intent: ToolCallIntent,
        run: RunContext,
    ) -> _PreparedCall | ToolOutcome:
        if intent.tool_name not in run.spec.tool_names:
            return self._failure(
                "tool_not_visible",
                ToolErrorCategory.PERMISSION,
                "Tool is not visible in this run",
            )
        registration = self._registry.resolve(intent.tool_name)
        if registration is None:
            return self._failure(
                "tool_not_found",
                ToolErrorCategory.VALIDATION,
                "Tool is not registered",
            )
        try:
            raw = json.loads(intent.arguments_json)
            if not isinstance(raw, dict):
                raise ValueError("arguments must be a JSON object")
            validated = registration.definition.input_model.model_validate(raw)
        except ValidationError as exc:
            denied = any(error["type"] == "policy_denied" for error in exc.errors())
            return self._failure(
                "command_not_allowed" if denied else "invalid_arguments",
                ToolErrorCategory.PERMISSION if denied else ToolErrorCategory.VALIDATION,
                "Tool arguments violate read-only policy"
                if denied
                else "Tool arguments failed validation",
            )
        except (json.JSONDecodeError, TypeError, ValueError):
            return self._failure(
                "invalid_arguments",
                ToolErrorCategory.VALIDATION,
                "Tool arguments failed validation",
            )
        return _PreparedCall(intent, registration, validated)

    async def _invoke(self, call: _PreparedCall, run: RunContext) -> ToolOutcome:
        intent = call.intent
        definition = call.registration.definition
        await self._propose(intent, run)
        digest = self._audit.input_digest(call.input)

        try:
            target_ids = await self._resolve_targets(definition, call.input, run)
        except TargetResolutionError as exc:
            error = self._error(
                "target_not_allowed",
                ToolErrorCategory.PERMISSION,
                exc.safe_message,
            )
            await self._audit.append(
                AuditEvent.DENIED,
                intent,
                run,
                (),
                digest,
                status=ToolStatus.DENIED.value,
                error_code=error.code,
            )
            return await self._finish_early(intent, run, error)

        if not await self._audit.append(
            AuditEvent.PROPOSED, intent, run, target_ids, digest
        ):
            return await self._finish_early(
                intent,
                run,
                self._error(
                    "audit_proposed_failed",
                    ToolErrorCategory.INTERNAL,
                    "Mandatory audit write failed",
                ),
            )

        if definition.target_kind is ToolTargetKind.HOST_SET:
            denied = await self._apply_policy(
                call, target_ids, digest, run
            )
            if denied is not None:
                return denied

        if not await self._audit.append(
            AuditEvent.STARTED, intent, run, target_ids, digest
        ):
            return await self._finish_early(
                intent,
                run,
                self._error(
                    "audit_started_failed",
                    ToolErrorCategory.INTERNAL,
                    "Mandatory audit write failed before execution",
                ),
            )

        execution = await self._executor.execute(
            call.registration, call.input, target_ids, run
        )
        if execution.error is not None:
            return await self._finish_result(
                intent,
                run,
                target_ids,
                digest,
                ToolResult.failed(execution.error, timing=execution.timing),
                ToolDirective.CONTINUE_REASONING,
            )
        assert execution.outcome is not None
        processed = self._outputs.validate(
            execution.outcome, definition, execution.timing
        )
        if isinstance(processed, ToolOutcome):
            return await self._finish_result(
                intent,
                run,
                target_ids,
                digest,
                processed.result,
                processed.directive,
                processed.directive_payload,
            )
        assert isinstance(processed, ProcessedHandlerOutput)
        result = await self._outputs.build_result(
            intent,
            target_ids,
            processed.output,
            execution.timing,
            run,
        )
        directive = processed.directive
        payload = processed.directive_payload
        if result.status not in (ToolStatus.SUCCESS, ToolStatus.PARTIAL) or (
            directive is ToolDirective.AWAIT_USER_INPUT
            and result.status is not ToolStatus.SUCCESS
        ):
            directive = ToolDirective.CONTINUE_REASONING
            payload = None
        return await self._finish_result(
            intent, run, target_ids, digest, result, directive, payload
        )

    async def _resolve_targets(
        self,
        definition: ToolDefinition,
        validated_input: BaseModel,
        run: RunContext,
    ) -> tuple[str, ...]:
        if run.spec.environment_id != self._environment_id:
            raise TargetResolutionError("Tool environment is not in inventory")
        if definition.target_kind is ToolTargetKind.NONE:
            return ()
        if definition.target_kind is ToolTargetKind.ENVIRONMENT:
            return (f"environment:{self._environment_id}",)
        target_ids = await self._targets.resolve(definition, validated_input, run)
        if not target_ids or any(not item for item in target_ids):
            raise TargetResolutionError("Tool target set is empty or unstable")
        if len(set(target_ids)) != len(target_ids):
            raise TargetResolutionError("Tool target set is not unique")
        return target_ids

    async def _apply_policy(
        self,
        call: _PreparedCall,
        target_ids: tuple[str, ...],
        digest: str,
        run: RunContext,
    ) -> ToolOutcome | None:
        intent = call.intent
        definition = call.registration.definition
        try:
            decision = await self._policy.evaluate(
                run.actor_id,
                run.spec.environment_id,
                definition,
                target_ids,
                call.input,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            error = self._error(
                "policy_evaluation_failed",
                ToolErrorCategory.INTERNAL,
                "Tool policy evaluation failed closed",
            )
            await self._audit.append(
                AuditEvent.FAILED,
                intent,
                run,
                target_ids,
                digest,
                status=ToolStatus.FAILED.value,
                error_code=error.code,
            )
            return await self._finish_early(intent, run, error)
        if decision.disposition is PolicyDisposition.ALLOW and definition.read_only:
            return None
        code = (
            "approval_required"
            if decision.disposition is PolicyDisposition.REQUIRE_APPROVAL
            or not definition.read_only
            else decision.reason_code
        )
        error = self._error(code, ToolErrorCategory.PERMISSION, decision.safe_reason)
        await self._audit.append(
            AuditEvent.DENIED,
            intent,
            run,
            target_ids,
            digest,
            status=ToolStatus.DENIED.value,
            error_code=code,
        )
        return await self._finish_early(intent, run, error)

    async def _finish_result(
        self,
        intent: ToolCallIntent,
        run: RunContext,
        target_ids: tuple[str, ...],
        digest: str,
        result: ToolResult,
        directive: ToolDirective,
        payload: BaseModel | None = None,
    ) -> ToolOutcome:
        event = (
            AuditEvent.COMPLETED
            if result.status in (ToolStatus.SUCCESS, ToolStatus.PARTIAL)
            else AuditEvent.FAILED
        )
        if not await self._audit.append(
            event,
            intent,
            run,
            target_ids,
            digest,
            status=result.status.value,
            error_code=result.error.code if result.error else None,
        ) and result.status in (ToolStatus.SUCCESS, ToolStatus.PARTIAL):
            result = ToolResult.partial(
                result.summary,
                data=result.data,
                error=self._error(
                    "audit_outcome_failed",
                    ToolErrorCategory.INTERNAL,
                    "Tool completed but outcome audit failed",
                ),
                timing=result.timing,
                target_results=result.target_results,
                evidence_refs=result.evidence_refs,
                raw_output_ref=result.raw_output_ref,
            )
        if (
            directive is ToolDirective.AWAIT_USER_INPUT
            and result.status is not ToolStatus.SUCCESS
        ):
            directive = ToolDirective.CONTINUE_REASONING
            payload = None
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
        return ToolOutcome(result, directive, payload)

    async def _reject_batch(
        self,
        intents: tuple[ToolCallIntent, ...],
        run: RunContext,
        code: str,
        message: str,
    ) -> tuple[ToolOutcome, ...]:
        outcomes = []
        for intent in intents:
            outcome = self._failure(code, ToolErrorCategory.PERMISSION, message)
            await self._record_preflight_failure(intent, run, outcome.result)
            outcomes.append(outcome)
        return tuple(outcomes)

    async def _record_preflight_failure(
        self,
        intent: ToolCallIntent,
        run: RunContext,
        result: ToolResult,
    ) -> None:
        await self._propose(intent, run)
        digest = hashlib.sha256(intent.arguments_json.encode("utf-8")).hexdigest()
        await self._audit.append(
            AuditEvent.DENIED
            if result.status is ToolStatus.DENIED
            else AuditEvent.FAILED,
            intent,
            run,
            (),
            digest,
            status=result.status.value,
            error_code=result.error.code if result.error else None,
        )
        await self._emit_early(
            intent,
            run,
            result.error.code if result.error else "tool_preflight_failed",
            result.status,
        )

    async def _propose(self, intent: ToolCallIntent, run: RunContext) -> None:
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

    async def _finish_early(
        self,
        intent: ToolCallIntent,
        run: RunContext,
        error: ToolErrorInfo,
    ) -> ToolOutcome:
        status = (
            ToolStatus.DENIED
            if error.category is ToolErrorCategory.PERMISSION
            else ToolStatus.FAILED
        )
        await self._emit_early(intent, run, error.code, status)
        return self._failure(error.code, error.category, error.safe_message)

    async def _emit_early(
        self,
        intent: ToolCallIntent,
        run: RunContext,
        code: str,
        status: ToolStatus,
    ) -> None:
        event = (
            RuntimeEventType.TOOL_DENIED
            if status is ToolStatus.DENIED
            else RuntimeEventType.TOOL_COMPLETED
        )
        await run.events.emit(
            event,
            {
                "call_id": intent.call_id,
                "tool_name": intent.tool_name,
                "status": status.value,
                "error_code": code,
            },
        )

    def _failure(
        self,
        code: str,
        category: ToolErrorCategory,
        message: str,
    ) -> ToolOutcome:
        error = self._error(code, category, message)
        result = (
            ToolResult.denied(error)
            if category is ToolErrorCategory.PERMISSION
            else ToolResult.failed(error)
        )
        return ToolOutcome(result, ToolDirective.CONTINUE_REASONING)

    def _error(
        self,
        code: str,
        category: ToolErrorCategory,
        message: str,
    ) -> ToolErrorInfo:
        return ToolErrorInfo(
            code,
            category,
            self._redactor.redact(message),
            False,
        )
