"""Two-stage governed lifecycle for every model-visible FleetOps Tool."""

from __future__ import annotations

import asyncio
from dataclasses import replace
import hashlib
import json
from uuid import uuid4

from pydantic import BaseModel, ValidationError

from fleetops.agent_runtime.events import RuntimeEventType
from fleetops.agent_runtime.run_context import RunContext
from fleetops.application.ports.audit import AuditEvent, AuditPort
from fleetops.application.ports.artifact import ArtifactStore
from fleetops.application.ports.local_execution import FrozenLocalExecution
from fleetops.application.ports.policy import (
    CapabilityProtocol,
    PermissionRequest,
    PolicyDisposition,
    PolicyDecision,
    PolicyEvaluator,
)
from fleetops.application.ports.redaction import Redactor
from fleetops.application.ports.target_resolver import (
    TargetResolutionError,
    TargetResolutionRequest,
    TargetResolver,
)
from fleetops.application.services.action_plan_service import (
    ActionPlan,
    ActionPlanService,
    ApprovalError,
    ApprovalRecord,
    ApprovalRequest,
    ApprovalService,
    ExecutionAuthorization,
    LocalCallApprovalSubject,
    RemoteActionPlanSubject,
    StepApprovalStatus,
)
from fleetops.application.services.capability_analysis import (
    CapabilityAnalysisError,
    FleetOpsPermissionRequestFactory,
)
from fleetops.tools.core.audit import ToolAudit
from fleetops.tools.core.execution import (
    HandlerExecutor,
    OutputProcessor,
    ProcessedHandlerOutput,
)
from fleetops.tools.core.preparation import PreparedExecution, ValidatedCall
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
    ToolValidationIssue,
    SessionAuthorizationDecision,
    SessionToolAuthorizer,
)
from fleetops.agents.fleetops.tool_calls import (
    ToolCallStatus,
    ToolCallTransitionPort,
)


_MAX_VALIDATION_ISSUES = 5
_MAX_VALIDATION_PATH_SEGMENTS = 12
_MAX_VALIDATION_TEXT_CHARS = 256


class ToolRuntime:
    """Prepare model proposals and execute only allowed or authorized work."""

    def __init__(
        self,
        registry: ToolRegistry,
        policy: PolicyEvaluator,
        targets: TargetResolver,
        audit: AuditPort,
        artifacts: ArtifactStore,
        redactor: Redactor,
        *,
        environment_id: str,
        max_concurrent_tools: int,
        permission_requests: FleetOpsPermissionRequestFactory,
        action_plans: ActionPlanService,
        approvals: ApprovalService,
        session_authorizer: SessionToolAuthorizer | None = None,
        tool_call_transitions: ToolCallTransitionPort | None = None,
    ) -> None:
        if not registry.frozen:
            raise ValueError("Tool registry must be frozen")
        self._registry = registry
        self._policy = policy
        self._targets = targets
        self._redactor = redactor
        self._environment_id = environment_id
        self._permission_requests = permission_requests
        self._action_plans = action_plans
        self._approvals = approvals
        self._session_authorizer = session_authorizer
        self._tool_call_transitions = tool_call_transitions
        self._audit = ToolAudit(audit)
        self._executor = HandlerExecutor(max_concurrent_tools)
        self._outputs = OutputProcessor(artifacts, redactor)

    async def invoke_many(
        self,
        intents: tuple[ToolCallIntent, ...],
        context: RunContext,
    ) -> tuple[ToolOutcome, ...]:
        """Preflight the complete batch before starting any Handler."""

        prepared = await self.prepare_many(intents, context)
        outcomes: list[ToolOutcome] = []
        for item in prepared:
            if isinstance(item, ToolOutcome):
                outcome = item
            else:
                outcome = await self._execute_prepared(item, context)
            if outcome.directive not in {
                ToolDirective.AWAIT_APPROVAL,
                ToolDirective.REQUEST_TASK_PLAN,
            }:
                await self._settle_tool_call(outcome, item.intent if isinstance(item, PreparedExecution) else intents[len(outcomes)], context)
            outcomes.append(outcome)
        return tuple(outcomes)

    def get_definition(self, name: str) -> ToolDefinition | None:
        registration = self._registry.resolve(name)
        return registration.definition if registration is not None else None

    async def prepare_many(
        self,
        intents: tuple[ToolCallIntent, ...],
        context: RunContext,
    ) -> tuple[PreparedExecution | ToolOutcome, ...]:
        """Resolve, validate, analyze, and authorize a complete proposal batch."""

        if not intents:
            return ()
        if len({intent.call_id for intent in intents}) != len(intents):
            return await self._reject_batch(
                intents,
                context,
                "duplicate_tool_call_id",
                "Tool call IDs must be unique within one response",
            )

        validated = tuple(self._validate(intent, context) for intent in intents)
        definitions = tuple(
            item.registration.definition
            for item in validated
            if isinstance(item, ValidatedCall)
        )
        if len(intents) > 1 and any(
            definition.may_suspend or not definition.read_only
            for definition in definitions
        ):
            return await self._reject_batch(
                intents,
                context,
                "mixed_suspending_or_effectful_tools",
                "A suspending or effectful Tool must be proposed alone",
            )

        results: list[PreparedExecution | ToolOutcome] = []
        for intent, item in zip(intents, validated, strict=True):
            if isinstance(item, ToolOutcome):
                await self._record_preflight_failure(intent, context, item.result)
                results.append(item)
            else:
                results.append(await self._govern(item, context))
        return tuple(results)

    async def approve_plan(
        self,
        plan: ActionPlan,
        *,
        actor_id: str,
        action_plan_hash: str,
        session_revision: int,
    ) -> tuple[ApprovalRecord, ExecutionAuthorization]:
        return await self._approvals.approve(
            plan,
            actor_id=actor_id,
            action_plan_hash=action_plan_hash,
            session_revision=session_revision,
        )

    async def deny_plan(
        self,
        plan: ActionPlan,
        *,
        actor_id: str,
        action_plan_hash: str,
        session_revision: int,
    ) -> ApprovalRecord:
        return await self._approvals.deny(
            plan,
            actor_id=actor_id,
            action_plan_hash=action_plan_hash,
            session_revision=session_revision,
        )

    async def decide_plan_step(
        self,
        plan: ActionPlan,
        *,
        step_id: str,
        approved: bool,
        actor_id: str,
        action_plan_hash: str,
        session_revision: int,
    ):
        return await self._approvals.decide_step(
            plan,
            step_id=step_id,
            approved=approved,
            actor_id=actor_id,
            action_plan_hash=action_plan_hash,
            session_revision=session_revision,
        )

    async def execute_authorized_plan(
        self,
        plan: ActionPlan,
        approval: ApprovalRecord,
        authorization: ExecutionAuthorization,
        context: RunContext,
    ) -> ToolOutcome:
        """Execute the exact frozen proposal through the same governance boundary."""

        try:
            self._action_plans.verify(plan)
            self._validate_resume_scope(plan, context)
            intent = ToolCallIntent(
                plan.source_call_id,
                plan.tool_name,
                json.dumps(
                    plan.validated_arguments,
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                ),
                requested_by_model=False,
            )
            validated = self._validate(intent, context)
            if isinstance(validated, ToolOutcome):
                return validated
            target_ids = await self._resolve_targets(
                validated.registration.definition, validated.input, context
            )
            permission = self._permission(validated, target_ids, context)
            if isinstance(plan.subject, LocalCallApprovalSubject):
                current_execution = permission.local_execution
                if current_execution is None:
                    raise ApprovalError(
                        "local_execution_not_normalized",
                        "Current local execution environment is unavailable",
                    )
                self._validate_local_resume_environment(
                    plan.subject.execution,
                    current_execution,
                )
                permission = replace(
                    permission,
                    local_execution=plan.subject.execution,
                )
            self._validate_frozen_plan(plan, validated, target_ids, permission)
            session_decision = None
            if self._session_authorizer is not None:
                session_decision = await self._session_authorizer.authorize(
                    validated.registration.definition,
                    validated.input.model_dump(mode="json"),
                    target_ids,
                    session_id=context.session_id,
                    workspace_root=context.workspace_root,
                )
            if session_decision is SessionAuthorizationDecision.ASK:
                decision = PolicyDecision(
                    PolicyDisposition.REQUIRE_APPROVAL,
                    "session_effect_approval_required",
                    "The frozen TaskPlan requires exact effect approval",
                    matched_rule_ids=("session:task-plan",),
                )
            elif session_decision is not None:
                return self._failure(
                    f"authorized_session_{session_decision.value}",
                    ToolErrorCategory.PERMISSION,
                    "Authorized write no longer matches the frozen Session scope",
                )
            else:
                decision = await self._policy.evaluate(permission)
            if decision.disposition is not PolicyDisposition.REQUIRE_APPROVAL:
                return self._failure(
                    "write_policy_must_require_approval",
                    ToolErrorCategory.PERMISSION,
                    "Authorized write no longer matches an approval-required policy rule",
                )
            if (
                decision.matched_rule_ids != plan.policy_rule_ids
                or decision.disposition.value != plan.policy_disposition
            ):
                return self._failure(
                    "policy_rule_changed",
                    ToolErrorCategory.PERMISSION,
                    "Authorized write policy rule changed after approval",
                )
            await self._approvals.consume(plan, approval, authorization)
        except asyncio.CancelledError:
            raise
        except (ApprovalError, CapabilityAnalysisError, TargetResolutionError) as exc:
            return self._failure(
                getattr(exc, "code", "authorized_resume_denied"),
                ToolErrorCategory.PERMISSION,
                getattr(exc, "safe_message", "Authorized plan failed final validation"),
            )
        except Exception:
            return self._failure(
                "authorized_resume_failed",
                ToolErrorCategory.INTERNAL,
                "Authorized plan failed final validation",
            )

        digest = self._audit.input_digest(validated.input)
        if not await self._audit.append(
            AuditEvent.AUTHORIZED,
            intent,
            context,
            target_ids,
            digest,
            plan_id=plan.plan_id,
            action_plan_hash=plan.action_plan_hash,
            approval_id=approval.approval_id,
            authorization_id=authorization.authorization_id,
        ):
            return self._failure(
                "audit_authorized_failed",
                ToolErrorCategory.INTERNAL,
                "Mandatory authorization audit failed; authorization was consumed",
            )
        execution_input, execution_targets = self._authorized_input(
            validated, target_ids, authorization
        )
        prepared = PreparedExecution(
            intent,
            validated.registration,
            execution_input,
            execution_targets,
            permission,
            digest,
        )
        outcome = await self._execute_prepared(
            prepared,
            context,
            plan=plan,
            approval=approval,
            authorization=authorization,
        )
        await self._settle_tool_call(outcome, intent, context)
        if (
            isinstance(authorization.subject, RemoteActionPlanSubject)
            and any(
                item.approval is StepApprovalStatus.USER_REJECTED
                for item in authorization.subject.step_approvals
            )
            and outcome.result.status is ToolStatus.SUCCESS
        ):
            outcome = replace(
                outcome,
                result=replace(
                    outcome.result,
                    status=ToolStatus.PARTIAL,
                    summary=f"{outcome.result.summary} Some steps were rejected and skipped.",
                ),
            )
        return outcome

    @staticmethod
    def _authorized_input(
        validated: ValidatedCall,
        target_ids: tuple[str, ...],
        authorization: ExecutionAuthorization,
    ) -> tuple[BaseModel, tuple[str, ...]]:
        if not isinstance(authorization.subject, RemoteActionPlanSubject):
            return validated.input, target_ids
        approvals = authorization.subject.step_approvals
        approved_ids = {
            item.step_id
            for item in approvals
            if item.approval is StepApprovalStatus.USER_APPROVED
        }
        payload = validated.input.model_dump(mode="json")
        batches = payload.get("batches")
        if not isinstance(batches, list):
            return validated.input, target_ids
        kept_batches = []
        kept_targets: list[str] = []
        for batch in batches:
            if not isinstance(batch, dict):
                continue
            writes = [
                step
                for step in batch.get("write_steps", [])
                if isinstance(step, dict) and step.get("step_id") in approved_ids
            ]
            if not writes:
                continue
            active_targets = tuple(
                dict.fromkeys(str(step["target_id"]) for step in writes)
            )
            approved_write_ids = {
                str(step["step_id"])
                for step in writes
            }
            verifications = [
                step
                for step in batch.get("verification_steps", [])
                if (
                    isinstance(step, dict)
                    and step.get("target_id") in active_targets
                    and (
                        step.get("kind") != "step_result"
                        or step.get("source_step_id") in approved_write_ids
                    )
                )
            ]
            kept_batches.append(
                {
                    **batch,
                    "target_ids": list(active_targets),
                    "write_steps": writes,
                    "verification_steps": verifications,
                }
            )
            kept_targets.extend(active_targets)
        payload["batches"] = kept_batches
        if "target_ids" in payload:
            payload["target_ids"] = list(dict.fromkeys(kept_targets))
        return (
            validated.registration.definition.input_model.model_validate(payload),
            tuple(dict.fromkeys(kept_targets)),
        )

    def _validate(
        self,
        intent: ToolCallIntent,
        run: RunContext,
    ) -> ValidatedCall | ToolOutcome:
        if intent.tool_name not in run.spec.tool_names:
            return self._failure(
                "tool_not_visible", ToolErrorCategory.PERMISSION, "Tool is not visible in this run"
            )
        registration = self._registry.resolve(intent.tool_name)
        if registration is None:
            return self._failure(
                "tool_not_found", ToolErrorCategory.VALIDATION, "Tool is not registered"
            )
        try:
            raw = json.loads(intent.arguments_json)
        except (json.JSONDecodeError, TypeError):
            return self._validation_failure(
                "invalid_json",
                "Tool arguments are not valid JSON",
                (
                    ToolValidationIssue(
                        code="invalid_json",
                        path=(),
                        message="tool arguments must be valid JSON",
                        correction="Rewrite the arguments as one valid JSON object.",
                    ),
                ),
            )
        if not isinstance(raw, dict):
            return self._validation_failure(
                "arguments_not_object",
                "Tool arguments must be a JSON object",
                (
                    ToolValidationIssue(
                        code="arguments_not_object",
                        path=(),
                        message="the top-level tool arguments must be an object",
                        correction="Wrap named tool fields in a JSON object.",
                    ),
                ),
            )
        try:
            validated = registration.definition.input_model.model_validate(raw)
        except ValidationError as exc:
            return self._validation_failure(
                "invalid_arguments",
                "Tool arguments failed validation",
                self._project_validation_issues(registration.definition, exc),
            )
        return ValidatedCall(intent, registration, validated)

    def _project_validation_issues(
        self,
        definition: ToolDefinition,
        error: ValidationError,
    ) -> tuple[ToolValidationIssue, ...]:
        projected = (
            definition.validation_error_projector(error)
            if definition.validation_error_projector is not None
            else ()
        )
        custom_codes = {issue.code for issue in projected}
        issues = list(projected)
        for item in error.errors(
            include_url=False,
            include_input=False,
            include_context=False,
        ):
            error_type = str(item["type"])
            if error_type in custom_codes:
                continue
            code, message, correction = self._default_validation_guidance(error_type)
            issues.append(
                ToolValidationIssue(
                    code=code,
                    path=tuple(item["loc"]),
                    message=message,
                    correction=correction,
                )
            )
        return self._bound_validation_issues(tuple(issues))

    @staticmethod
    def _default_validation_guidance(error_type: str) -> tuple[str, str, str]:
        if error_type == "missing":
            return (
                "missing_field",
                "a required field is missing",
                "Add the required field at the reported path.",
            )
        if error_type == "extra_forbidden":
            return (
                "extra_field_not_allowed",
                "an unrecognized field is not allowed",
                "Remove the field at the reported path.",
            )
        return (
            "invalid_field",
            "a field does not satisfy the Tool schema",
            "Correct the value at the reported path to match the Tool schema.",
        )

    def _bound_validation_issues(
        self, issues: tuple[ToolValidationIssue, ...]
    ) -> tuple[ToolValidationIssue, ...]:
        bounded = []
        for issue in issues[:_MAX_VALIDATION_ISSUES]:
            path = tuple(
                segment if isinstance(segment, (str, int)) else str(segment)
                for segment in issue.path[:_MAX_VALIDATION_PATH_SEGMENTS]
            )
            if issue.code == "extra_field_not_allowed" and path:
                path = (*path[:-1], "*")
            bounded.append(
                ToolValidationIssue(
                    code=self._bounded_text(issue.code),
                    path=path,
                    message=self._bounded_text(issue.message),
                    correction=(
                        self._bounded_text(issue.correction)
                        if issue.correction is not None
                        else None
                    ),
                )
            )
        return tuple(bounded)

    def _bounded_text(self, value: str) -> str:
        return self._redactor.redact(value)[:_MAX_VALIDATION_TEXT_CHARS]

    async def _govern(
        self, call: ValidatedCall, run: RunContext
    ) -> PreparedExecution | ToolOutcome:
        intent = call.intent
        definition = call.registration.definition
        await self._propose(intent, run)
        digest = self._audit.input_digest(call.input)
        try:
            target_ids = await self._resolve_targets(definition, call.input, run)
        except TargetResolutionError as exc:
            return await self._deny_prepared(
                intent, run, (), digest, "target_not_allowed", exc.safe_message
            )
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
        try:
            permission = self._permission(call, target_ids, run)
            session_decision = None
            if self._session_authorizer is not None:
                session_decision = await self._session_authorizer.authorize(
                    definition,
                    call.input.model_dump(mode="json"),
                    target_ids,
                    session_id=run.session_id,
                    workspace_root=run.workspace_root,
                )
            if session_decision is SessionAuthorizationDecision.ALLOW:
                decision = PolicyDecision(
                    PolicyDisposition.ALLOW,
                    "session_scope_allowed",
                    "Frozen Session scope and TaskPlan allow this operation",
                    matched_rule_ids=("session:task-plan",),
                )
            elif session_decision is SessionAuthorizationDecision.ASK:
                decision = PolicyDecision(
                    PolicyDisposition.REQUIRE_APPROVAL,
                    "session_effect_approval_required",
                    "The frozen TaskPlan requires exact effect approval",
                    matched_rule_ids=("session:task-plan",),
                )
            elif session_decision in {
                SessionAuthorizationDecision.DENY,
                SessionAuthorizationDecision.REPLAN,
            }:
                code = (
                    "task_plan_revision_required"
                    if session_decision is SessionAuthorizationDecision.REPLAN
                    else "session_scope_denied"
                )
                return await self._deny_prepared(
                    intent, run, target_ids, digest, code,
                    (
                        "A matching approved TaskPlan is required. Call "
                        "fleetops_present_plan with a complete plan for the user's "
                        "original requested change."
                        if session_decision is SessionAuthorizationDecision.REPLAN
                        else "Operation is outside the approved Session scope or TaskPlan"
                    ),
                    retryable=session_decision is SessionAuthorizationDecision.REPLAN,
                    directive=(
                        ToolDirective.REQUEST_TASK_PLAN
                        if session_decision is SessionAuthorizationDecision.REPLAN
                        else ToolDirective.CONTINUE_REASONING
                    ),
                )
            else:
                decision = await self._policy.evaluate(permission)
        except asyncio.CancelledError:
            raise
        except CapabilityAnalysisError as exc:
            return await self._deny_prepared(
                intent, run, target_ids, digest, exc.code, exc.safe_message
            )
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

        if decision.disposition is PolicyDisposition.DENY:
            return await self._deny_prepared(
                intent,
                run,
                target_ids,
                digest,
                decision.reason_code,
                decision.safe_reason,
                stage=decision.stage.value if decision.stage else None,
                batch_id=decision.batch_id,
                step_id=decision.step_id,
                target_id=decision.target_id,
            )
        if decision.disposition is PolicyDisposition.REQUIRE_APPROVAL:
            return await self._await_approval(
                call, target_ids, digest, permission, decision, run
            )
        if (
            not definition.read_only
            and permission.protocol is not CapabilityProtocol.LOCAL_SHELL
            and session_decision is not SessionAuthorizationDecision.ALLOW
        ):
            return await self._deny_prepared(
                intent,
                run,
                target_ids,
                digest,
                "write_policy_must_require_approval",
                "Write execution requires an explicit approval decision",
            )
        return PreparedExecution(
            intent, call.registration, call.input, target_ids, permission, digest
        )

    def _permission(
        self,
        call: ValidatedCall,
        target_ids: tuple[str, ...],
        run: RunContext,
    ) -> PermissionRequest:
        definition = call.registration.definition
        return self._permission_requests.build(
            actor_id=run.actor_id,
            environment_id=run.spec.environment_id,
            protocol=definition.protocol,
            target_ids=target_ids,
            validated_input=call.input,
            read_only=definition.read_only,
            risk=definition.risk.value,
            timeout_seconds=definition.timeout_seconds,
            concurrency_safe=definition.concurrency_safe,
            tool_name=definition.name,
            tool_schema_hash=definition.schema_hash,
            workspace_root=run.workspace_root,
            session_id=run.session_id,
            source_run_id=run.run_id,
            source_call_id=call.intent.call_id,
        )

    async def _await_approval(
        self,
        call: ValidatedCall,
        target_ids: tuple[str, ...],
        digest: str,
        permission: PermissionRequest,
        decision,
        run: RunContext,
    ) -> ToolOutcome:
        definition = call.registration.definition
        if definition.read_only:
            return await self._deny_prepared(
                call.intent,
                run,
                target_ids,
                digest,
                "read_approval_not_supported",
                "Read-only capability cannot create a write approval plan",
            )
        if run.session_id is None or run.session_revision is None:
            return await self._deny_prepared(
                call.intent,
                run,
                target_ids,
                digest,
                "approval_requires_session",
                "Write proposal requires a typed Session",
            )
        plan = self._action_plans.create(
            actor_id=run.actor_id,
            session_id=run.session_id,
            session_revision=run.session_revision,
            environment_id=run.spec.environment_id,
            source_run_id=run.run_id,
            source_call_id=call.intent.call_id,
            tool_name=call.intent.tool_name,
            target_ids=target_ids,
            validated_arguments=call.input.model_dump(mode="json"),
            permission=permission,
            decision=decision,
        )
        if self._tool_call_transitions is not None:
            save_plan = getattr(self._tool_call_transitions, "save_action_plan", None)
            if save_plan is not None:
                await save_plan(plan)
        if not await self._audit.append(
            AuditEvent.AWAITING_APPROVAL,
            call.intent,
            run,
            target_ids,
            digest,
            status=ToolStatus.SUCCESS.value,
            plan_id=plan.plan_id,
            action_plan_hash=plan.action_plan_hash,
        ):
            return await self._finish_early(
                call.intent,
                run,
                self._error(
                    "audit_approval_request_failed",
                    ToolErrorCategory.INTERNAL,
                    "Mandatory approval-request audit failed",
                ),
            )
        result = ToolResult.success(
            "Exact action plan is waiting for approval",
            data={
                "plan_id": plan.plan_id,
                "action_plan_hash": plan.action_plan_hash,
                "expires_at": plan.expires_at.isoformat(),
            },
        )
        await run.events.emit(
            RuntimeEventType.APPROVAL_REQUESTED,
            {
                "call_id": call.intent.call_id,
                "tool_name": call.intent.tool_name,
                "status": result.status.value,
                "directive": ToolDirective.AWAIT_APPROVAL.value,
                "plan_id": plan.plan_id,
                "action_plan_hash": plan.action_plan_hash,
                "expires_at": plan.expires_at.isoformat(),
            },
        )
        return ToolOutcome(
            result,
            ToolDirective.AWAIT_APPROVAL,
            ApprovalRequest(plan=plan, subject=plan.subject),
        )

    async def _execute_prepared(
        self,
        prepared: PreparedExecution,
        run: RunContext,
        *,
        plan: ActionPlan | None = None,
        approval: ApprovalRecord | None = None,
        authorization: ExecutionAuthorization | None = None,
    ) -> ToolOutcome:
        if not await self._audit.append(
            AuditEvent.STARTED,
            prepared.intent,
            run,
            prepared.target_ids,
            prepared.input_digest,
            plan_id=plan.plan_id if plan else None,
            action_plan_hash=plan.action_plan_hash if plan else None,
            approval_id=approval.approval_id if approval else None,
            authorization_id=authorization.authorization_id if authorization else None,
        ):
            return await self._finish_early(
                prepared.intent,
                run,
                self._error(
                    "audit_started_failed",
                    ToolErrorCategory.INTERNAL,
                    "Mandatory audit write failed before execution",
                ),
            )
        if self._tool_call_transitions is not None and run.session_id is not None:
            await self._tool_call_transitions.mark_tool_call_running(
                run.session_id,
                prepared.intent.call_id,
                operation_run_id=run.run_id,
                operation_call_id=f"op-{uuid4().hex}",
            )
        execution = await self._executor.execute(
            prepared.registration,
            prepared.input,
            prepared.target_ids,
            run,
            intent=prepared.intent,
            plan=plan,
            approval=approval,
            authorization=authorization,
            local_execution=prepared.permission.local_execution,
        )
        if execution.error is not None:
            return await self._finish_result(
                prepared,
                run,
                ToolResult.failed(execution.error, timing=execution.timing),
                ToolDirective.CONTINUE_REASONING,
                plan=plan,
                approval=approval,
                authorization=authorization,
            )
        assert execution.outcome is not None
        processed = self._outputs.validate(
            execution.outcome, prepared.registration.definition, execution.timing
        )
        if isinstance(processed, ToolOutcome):
            return await self._finish_result(
                prepared,
                run,
                processed.result,
                processed.directive,
                processed.directive_payload,
                plan=plan,
                approval=approval,
                authorization=authorization,
            )
        assert isinstance(processed, ProcessedHandlerOutput)
        result = await self._outputs.build_result(
            prepared.intent,
            prepared.target_ids,
            processed.output,
            execution.timing,
            run,
        )
        directive = processed.directive
        payload = processed.directive_payload
        if result.status not in (ToolStatus.SUCCESS, ToolStatus.PARTIAL):
            directive = ToolDirective.CONTINUE_REASONING
            payload = None
        return await self._finish_result(
            prepared,
            run,
            result,
            directive,
            payload,
            plan=plan,
            approval=approval,
            authorization=authorization,
        )

    async def _settle_tool_call(
        self,
        outcome: ToolOutcome,
        intent: ToolCallIntent,
        run: RunContext,
    ) -> None:
        run.usage.record_tool(latency_ms=outcome.result.timing.duration_ms)
        if self._tool_call_transitions is None or run.session_id is None:
            return
        result = outcome.result
        status = (
            ToolCallStatus.COMPLETED
            if result.status in {ToolStatus.SUCCESS, ToolStatus.PARTIAL}
            else ToolCallStatus.ERROR
        )
        error = None
        if result.error is not None:
            error = {
                "code": result.error.code,
                "category": result.error.category.value,
                "safe_message": result.error.safe_message,
                "retryable": result.error.retryable,
            }
        await self._tool_call_transitions.finish_tool_call(
            run.session_id,
            intent.call_id,
            status=status,
            result={
                "status": result.status.value,
                "summary": result.summary,
                "data": dict(result.data),
                "duration_ms": result.timing.duration_ms,
                "attempts": result.timing.attempts,
            },
            error=error,
            artifact_ids=result.artifact_refs,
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
        target_ids = await self._targets.resolve(
            TargetResolutionRequest(
                environment_id=run.spec.environment_id,
                validated_input=validated_input,
            )
        )
        if not target_ids or any(not item for item in target_ids):
            raise TargetResolutionError("Tool target set is empty or unstable")
        if len(set(target_ids)) != len(target_ids):
            raise TargetResolutionError("Tool target set is not unique")
        return target_ids

    def _validate_resume_scope(self, plan: ActionPlan, run: RunContext) -> None:
        if (
            plan.actor_id != run.actor_id
            or plan.environment_id != run.spec.environment_id
            or plan.session_id != run.session_id
        ):
            raise ApprovalError("authorized_resume_scope_mismatch", "Resume scope does not match plan")

    def _validate_frozen_plan(
        self,
        plan: ActionPlan,
        call: ValidatedCall,
        target_ids: tuple[str, ...],
        permission: PermissionRequest,
    ) -> None:
        if call.registration.definition.schema_hash != plan.tool_schema_hash:
            raise ApprovalError("tool_schema_changed", "Tool schema changed after approval")
        if call.input.model_dump(mode="json") != plan.validated_arguments:
            raise ApprovalError("action_plan_arguments_changed", "Action plan arguments changed")
        if target_ids != plan.target_ids:
            raise ApprovalError("action_plan_targets_changed", "Action plan targets changed")
        if self._action_plans.permission_snapshot(permission) != plan.permission_snapshot:
            raise ApprovalError("permission_scope_changed", "Permission scope changed after approval")

    @staticmethod
    def _validate_local_resume_environment(
        frozen: FrozenLocalExecution,
        current: FrozenLocalExecution,
    ) -> None:
        if (
            frozen.parser_id != current.parser_id
            or frozen.parser_version != current.parser_version
            or frozen.policy_version != current.policy_version
            or frozen.executor_version != current.executor_version
            or frozen.settings != current.settings
        ):
            raise ApprovalError(
                "local_execution_environment_changed",
                "Local execution environment changed after approval",
            )

    async def _finish_result(
        self,
        prepared: PreparedExecution,
        run: RunContext,
        result: ToolResult,
        directive: ToolDirective,
        payload: BaseModel | None = None,
        *,
        plan: ActionPlan | None = None,
        approval: ApprovalRecord | None = None,
        authorization: ExecutionAuthorization | None = None,
    ) -> ToolOutcome:
        event = (
            AuditEvent.COMPLETED
            if result.status in (ToolStatus.SUCCESS, ToolStatus.PARTIAL)
            else AuditEvent.FAILED
        )
        if not await self._audit.append(
            event,
            prepared.intent,
            run,
            prepared.target_ids,
            prepared.input_digest,
            status=result.status.value,
            error_code=result.error.code if result.error else None,
            plan_id=plan.plan_id if plan else None,
            action_plan_hash=plan.action_plan_hash if plan else None,
            approval_id=approval.approval_id if approval else None,
            authorization_id=authorization.authorization_id if authorization else None,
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
                artifact_refs=result.artifact_refs,
            )
        if directive is ToolDirective.AWAIT_USER_INPUT and result.status is not ToolStatus.SUCCESS:
            directive = ToolDirective.CONTINUE_REASONING
            payload = None
        await run.events.emit(
            RuntimeEventType.TOOL_COMPLETED,
            {
                "call_id": prepared.intent.call_id,
                "tool_name": prepared.intent.tool_name,
                "status": result.status.value,
                "error_code": result.error.code if result.error else None,
                "evidence_refs": list(result.artifact_refs),
            },
        )
        return ToolOutcome(result, directive, payload)

    async def _deny_prepared(
        self,
        intent: ToolCallIntent,
        run: RunContext,
        target_ids: tuple[str, ...],
        digest: str,
        code: str,
        message: str,
        *,
        stage: str | None = None,
        batch_id: str | None = None,
        step_id: str | None = None,
        target_id: str | None = None,
        retryable: bool = False,
        directive: ToolDirective = ToolDirective.CONTINUE_REASONING,
    ) -> ToolOutcome:
        error = ToolErrorInfo(
            code=code,
            category=ToolErrorCategory.PERMISSION,
            safe_message=self._redactor.redact(message),
            retryable=retryable,
            stage=stage,
            batch_id=batch_id,
            step_id=step_id,
            target_id=target_id,
        )
        await self._audit.append(
            AuditEvent.DENIED,
            intent,
            run,
            target_ids,
            digest,
            status=ToolStatus.DENIED.value,
            error_code=error.code,
        )
        return await self._finish_early(intent, run, error, directive=directive)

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
        self, intent: ToolCallIntent, run: RunContext, result: ToolResult
    ) -> None:
        await self._propose(intent, run)
        digest = hashlib.sha256(intent.arguments_json.encode("utf-8")).hexdigest()
        await self._audit.append(
            AuditEvent.DENIED if result.status is ToolStatus.DENIED else AuditEvent.FAILED,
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
        *,
        directive: ToolDirective = ToolDirective.CONTINUE_REASONING,
    ) -> ToolOutcome:
        status = (
            ToolStatus.DENIED
            if error.category is ToolErrorCategory.PERMISSION
            else ToolStatus.FAILED
        )
        await self._emit_early(intent, run, error.code, status)
        result = (
            ToolResult.denied(error)
            if status is ToolStatus.DENIED
            else ToolResult.failed(error)
        )
        return ToolOutcome(result, directive)

    async def _emit_early(
        self, intent: ToolCallIntent, run: RunContext, code: str, status: ToolStatus
    ) -> None:
        event = RuntimeEventType.TOOL_DENIED if status is ToolStatus.DENIED else RuntimeEventType.TOOL_COMPLETED
        await run.events.emit(
            event,
            {
                "call_id": intent.call_id,
                "tool_name": intent.tool_name,
                "status": status.value,
                "error_code": code,
            },
        )

    def _failure(self, code: str, category: ToolErrorCategory, message: str) -> ToolOutcome:
        error = self._error(code, category, message)
        result = ToolResult.denied(error) if category is ToolErrorCategory.PERMISSION else ToolResult.failed(error)
        return ToolOutcome(result, ToolDirective.CONTINUE_REASONING)

    def _validation_failure(
        self,
        code: str,
        message: str,
        issues: tuple[ToolValidationIssue, ...],
    ) -> ToolOutcome:
        error = ToolErrorInfo(
            code=code,
            category=ToolErrorCategory.VALIDATION,
            safe_message=self._redactor.redact(message),
            retryable=True,
            issues=self._bound_validation_issues(issues),
        )
        return ToolOutcome(ToolResult.failed(error), ToolDirective.CONTINUE_REASONING)

    def _error(
        self,
        code: str,
        category: ToolErrorCategory,
        message: str,
        *,
        stage: str | None = None,
        batch_id: str | None = None,
        step_id: str | None = None,
        target_id: str | None = None,
    ) -> ToolErrorInfo:
        return ToolErrorInfo(
            code,
            category,
            self._redactor.redact(message),
            False,
            stage=stage,
            batch_id=batch_id,
            step_id=step_id,
            target_id=target_id,
        )
