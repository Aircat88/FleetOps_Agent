"""Authoritative Phase 6 lifecycle for every model-visible FleetOps Tool."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from pydantic import BaseModel, ValidationError

from fleetops.agent_runtime.events import RuntimeEventType
from fleetops.agent_runtime.run_context import RunContext
from fleetops.agents.fleetops.tool_calls import (
    DispatchPhase,
    ToolCallStatus,
    ToolCallTransitionPort,
)
from fleetops.application.ports.audit import AuditEvent, AuditPort
from fleetops.application.ports.artifact import ArtifactStore
from fleetops.application.ports.policy import (
    CapabilityClause,
    CapabilityProtocol,
    EffectClass,
    PermissionRequest,
    PlanStage,
    PolicyDisposition,
    PolicyDecision,
    PolicyEvaluator,
    ResourceKind,
    ResourceRef,
)
from fleetops.application.ports.plugin import PluginAvailabilityPort
from fleetops.application.ports.local_execution import (
    FrozenLocalExecution,
    LocalExecutionAction,
    LocalRetentionScope,
    local_actual_effect,
)
from fleetops.application.ports.redaction import Redactor
from fleetops.application.ports.target_resolver import (
    TargetResolutionError,
    TargetResolutionRequest,
    TargetResolver,
)
from fleetops.application.services.capability_analysis import (
    CapabilityAnalysisError,
    FleetOpsPermissionRequestFactory,
)
from fleetops.application.services.interaction_service import (
    InteractionIntent,
    InteractionKind,
    InteractionRequest,
    InteractionService,
)
from fleetops.application.services.verification_service import (
    VerificationDisposition,
    VerificationFact,
)
from fleetops.application.services.prepared_action_service import (
    GovernanceDecision,
    LocalExecutionSnapshot,
    NoExecutionSnapshot,
    PolicySnapshot,
    PreparedAction,
    PreparedActionService,
    ReusableGrant,
    SingleUseAuthorization,
)
from fleetops.tools.core.audit import ToolAudit
from fleetops.tools.core.execution import HandlerExecutor, OutputProcessor, ProcessedHandlerOutput
from fleetops.tools.core.preparation import ValidatedCall
from fleetops.tools.core.registry import ToolRegistry
from fleetops.tools.core.types import (
    PreparedOperation,
    ReconcileContext,
    RepairOwner,
    RetryPolicy,
    SessionAuthorizationDecision,
    SessionToolAuthorizer,
    ToolCallIntent,
    ToolDefinition,
    ToolErrorCategory,
    ToolErrorInfo,
    ToolEffectMode,
    ToolOutcome,
    ToolPrepareContext,
    ToolResult,
    ToolReceipt,
    ToolStatus,
    ToolTiming,
    ToolTargetKind,
    ToolValidationIssue,
)


@dataclass(frozen=True, slots=True)
class _CallPreflight:
    target_ids: tuple[str, ...]
    permission: PermissionRequest


@dataclass(frozen=True, slots=True)
class _CallPreflightFailure:
    exception: Exception


class Phase6ToolPersistence(ToolCallTransitionPort, Protocol):
    async def get_session(self, session_id: str): ...
    async def list_tool_calls(self, session_id: str): ...
    async def save_prepared_action(self, action: PreparedAction) -> None: ...
    async def get_prepared_action(self, action_id: str) -> PreparedAction | None: ...
    async def save_governance_decision(
        self, session_id: str, decision: GovernanceDecision
    ) -> None: ...
    async def prepare_effect_tool_call(
        self, session_id: str, source_call_id: str, *,
        action: PreparedAction, decision: GovernanceDecision,
    ) -> bool: ...
    async def save_authorization(
        self, authorization: SingleUseAuthorization
    ) -> None: ...
    async def save_reusable_grant(self, grant: ReusableGrant) -> None: ...
    async def save_interaction(self, request: InteractionRequest) -> None: ...
    async def get_interaction(self, interaction_id: str) -> InteractionRequest | None: ...
    async def compare_and_set_interaction(
        self, replacement: InteractionRequest, *, expected_record_revision: int
    ) -> bool: ...
    async def finalize_effect_tool_call(
        self, session_id: str, source_call_id: str, *, status: ToolCallStatus,
        result, error, artifact_ids: tuple[str, ...], receipt: ToolReceipt,
        verification_fact: VerificationFact,
    ) -> bool: ...


def _grant_paths(arguments: Mapping[str, object] | object) -> tuple[str, ...]:
    if not isinstance(arguments, Mapping):
        return ()
    values: list[str] = []
    for key in ("path", "local_path", "remote_path"):
        value = arguments.get(key)
        if isinstance(value, str):
            values.append(value)
    files = arguments.get("files")
    if isinstance(files, (list, tuple)):
        for item in files:
            if isinstance(item, Mapping) and isinstance(item.get("path"), str):
                values.append(item["path"])
            elif isinstance(item, str):
                values.append(item)
    return tuple(dict.fromkeys(values))


class ToolRuntime:
    """Validate semantic calls, freeze effects, govern, dispatch, and finalize."""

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
        max_inline_output_bytes: int = 16 * 1024,
        session_authorizer: SessionToolAuthorizer | None = None,
        tool_call_transitions: ToolCallTransitionPort | None = None,
        persistence: Phase6ToolPersistence | None = None,
        prepared_actions: PreparedActionService | None = None,
        plugin_availability: PluginAvailabilityPort | None = None,
    ) -> None:
        if not registry.frozen:
            raise ValueError("Tool registry must be frozen")
        self._registry = registry
        self._policy = policy
        self._targets = targets
        self._redactor = redactor
        self._environment_id = environment_id
        self._permission_requests = permission_requests
        self._session_authorizer = session_authorizer
        self._transitions = tool_call_transitions or persistence
        self._persistence = persistence
        self._prepared_actions = prepared_actions or PreparedActionService()
        self._plugin_availability = plugin_availability
        self._interactions = InteractionService(persistence) if persistence else None
        self._audit = ToolAudit(audit)
        self._executor = HandlerExecutor(max_concurrent_tools)
        self._outputs = OutputProcessor(
            artifacts, redactor, max_inline_bytes=max_inline_output_bytes
        )

    def get_definition(self, name: str) -> ToolDefinition | None:
        registration = self._registry.resolve(name)
        return registration.definition if registration else None

    async def invoke_many(
        self, intents: tuple[ToolCallIntent, ...], context: RunContext
    ) -> tuple[ToolOutcome, ...]:
        if not intents:
            return ()
        if len({item.call_id for item in intents}) != len(intents):
            return tuple(
                [await self._early_failure(
                    item, context, self._failure(
                        "duplicate_tool_call_id", ToolErrorCategory.VALIDATION,
                        "Tool call IDs must be unique within one model response.",
                        failed_precondition="unique_source_call_id",
                        required_change="Generate one unique call ID per Tool call.",
                    )
                ) for item in intents]
            )

        validated = tuple(self._validate(item, context) for item in intents)
        preflights: dict[str, _CallPreflight] = {}
        if len(intents) > 1:
            dynamic_calls = tuple(
                item for item in validated
                if isinstance(item, ValidatedCall)
                and item.registration.definition.effect_mode is ToolEffectMode.DYNAMIC
            )
            dynamic_preflights = await asyncio.gather(
                *(self._preflight_dynamic_call(item, context) for item in dynamic_calls)
            )
            failures = {
                item.intent.call_id: preflight.exception
                for item, preflight in zip(dynamic_calls, dynamic_preflights, strict=True)
                if isinstance(preflight, _CallPreflightFailure)
            }
            if failures:
                outcomes = []
                for intent, item in zip(intents, validated, strict=True):
                    if isinstance(item, ToolOutcome):
                        outcomes.append(await self._early_failure(intent, context, item))
                    elif intent.call_id in failures:
                        await self._propose(intent, context)
                        outcomes.append(await self._prepare_failure(
                            intent, context, failures[intent.call_id],
                            stage="permission_analysis",
                            failed_precondition="permission_request_build",
                        ))
                    else:
                        outcomes.append(await self._early_failure(
                            intent, context, self._failure(
                                "dynamic_batch_preflight_failed",
                                ToolErrorCategory.VALIDATION,
                                "A dynamic Tool in this batch could not be classified safely.",
                                failed_precondition="dynamic_batch_preflight",
                                required_change=(
                                    "Submit calls separately after the Runtime preparation "
                                    "failure is repaired."
                                ),
                                repair_owner=RepairOwner.RUNTIME,
                                retry_policy=RetryPolicy.NEVER,
                            )
                        ))
                return tuple(outcomes)
            preflights = {
                item.intent.call_id: preflight
                for item, preflight in zip(dynamic_calls, dynamic_preflights, strict=True)
                if isinstance(preflight, _CallPreflight)
            }
        if len(intents) > 1 and any(
            isinstance(item, ValidatedCall)
            and not self._batch_call_is_read(item, preflights.get(item.intent.call_id))
            and (
                item.registration.definition.effect_mode is ToolEffectMode.DYNAMIC
                or not item.registration.definition.read_only
                or item.registration.definition.may_suspend
            )
            for item in validated
        ):
            return tuple(
                [await self._early_failure(
                    item, context, self._failure(
                        "mixed_suspending_or_effectful_tools",
                        ToolErrorCategory.VALIDATION,
                        "A suspending or effectful Tool must be proposed alone.",
                        failed_precondition="serial_effect_batch",
                        required_change="Submit the effectful or suspending call by itself.",
                    )
                ) for item in intents]
            )

        if len(intents) > 1 and any(
            isinstance(item, ValidatedCall)
            and not self._batch_call_is_read(item, preflights.get(item.intent.call_id))
            for item in validated
        ):
            # Read-only tools can still own non-thread-safe local state. Preserve the
            # model's call order for those tools instead of treating the batch as an
            # effectful operation or racing their shared adapter state.
            results = []
            for intent, item in zip(intents, validated, strict=True):
                results.append(
                    await (
                        self._early_failure(intent, context, item)
                        if isinstance(item, ToolOutcome)
                        else self._invoke_validated(
                            item, context, preflight=preflights.get(item.intent.call_id)
                        )
                    )
                )
            return tuple(results)

        return tuple(await asyncio.gather(*(
            self._early_failure(intent, context, item)
            if isinstance(item, ToolOutcome)
            else self._invoke_validated(
                item, context, preflight=preflights.get(item.intent.call_id)
            )
            for intent, item in zip(intents, validated, strict=True)
        )))

    async def _preflight_dynamic_call(
        self, call: ValidatedCall, run: RunContext
    ) -> _CallPreflight | _CallPreflightFailure:
        try:
            targets = await self._resolve_targets(
                call.registration.definition, call.input, run
            )
            permission = await asyncio.to_thread(
                self._permission, call, targets, run
            )
            return _CallPreflight(targets, permission)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return _CallPreflightFailure(exc)

    @staticmethod
    def _batch_call_is_read(
        call: ValidatedCall, preflight: _CallPreflight | None
    ) -> bool:
        definition = call.registration.definition
        if definition.may_suspend:
            return False
        if definition.effect_mode is not ToolEffectMode.DYNAMIC:
            return definition.read_only and definition.concurrency_safe
        execution = preflight.permission.local_execution if preflight else None
        return (
            execution is not None
            and execution.action is LocalExecutionAction.START
            and execution.retention_scope is LocalRetentionScope.RUN
            and local_actual_effect(execution) == "read"
        )

    async def resume_interaction(
        self, request: InteractionRequest, run: RunContext
    ) -> ToolOutcome:
        if request.status.value not in {"answered", "approved", "rejected", "expired"}:
            raise ValueError("Interaction must be decided before resume")
        if request.source_call_id is None or run.session_id != request.session_id:
            raise ValueError("Interaction continuation scope does not match")
        if request.kind is not InteractionKind.APPROVAL:
            if request.status.value != "answered":
                outcome = self._failure(
                    "interaction_not_answered", ToolErrorCategory.PERMISSION,
                    "The user interaction was not answered.",
                    failed_precondition="user_response",
                    required_change="The user must answer the pending interaction.",
                    repair_owner=RepairOwner.USER,
                    retry_policy=RetryPolicy.AFTER_USER_ACTION,
                )
            else:
                outcome = ToolOutcome(ToolResult.success(
                    "User supplied the requested information.",
                    data={"response": dict(request.response or {})},
                ))
            return await self._settle(
                outcome, ToolCallIntent(request.source_call_id, "interaction_result", "{}", False), run
            )
        if request.status.value != "approved":
            return await self._settle(
                self._failure(
                    "prepared_action_rejected", ToolErrorCategory.PERMISSION,
                    "The user rejected or did not approve the prepared action.",
                    failed_precondition="user_approval",
                    required_change="Only a new user decision may authorize a new action.",
                    repair_owner=RepairOwner.USER,
                    retry_policy=RetryPolicy.AFTER_USER_ACTION,
                ), ToolCallIntent(request.source_call_id, "prepared_action", "{}", False), run
            )
        assert request.prepared_action_id and self._persistence
        action = await self._persistence.get_prepared_action(request.prepared_action_id)
        if action is None or action.action_hash != request.prepared_action_hash:
            raise ValueError("approved Interaction does not bind a PreparedAction")
        self._prepared_actions.verify(action)
        now = datetime.now(timezone.utc)
        if action.expires_at <= now:
            raise ValueError("PreparedAction has expired")
        if action.actor_id != run.actor_id or action.session_id != run.session_id:
            raise ValueError("PreparedAction continuation scope does not match")
        session = await self._persistence.get_session(request.session_id)
        if session is None or (
            session.scope_revision != action.session_scope_revision
            or session.workspace_root != action.workspace_root
            or run.spec.policy_version != action.policy_snapshot.policy_version
        ):
            raise ValueError("PreparedAction Session snapshot changed")
        registration = self._registry.resolve(action.tool_name)
        if registration is None:
            return await self._settle(
                self._failure(
                    "tool_removed", ToolErrorCategory.VALIDATION,
                    "The prepared Tool is no longer available in the current product configuration.",
                    failed_precondition="tool_available",
                    required_change="Submit the task again using the current governed capability set.",
                    repair_owner=RepairOwner.MODEL,
                    retry_policy=RetryPolicy.AFTER_INPUT_CHANGE,
                ), ToolCallIntent(action.source_call_id, action.tool_name, "{}", False), run,
            )
        if (
            registration.definition.schema_hash != action.tool_schema_hash
            or registration.binding_hash != action.tool_binding_hash
        ):
            raise ValueError("PreparedAction Tool snapshot changed")
        value = registration.definition.input_model.model_validate(action.normalized_arguments)
        call = ValidatedCall(
            ToolCallIntent(action.source_call_id, action.tool_name,
                           json.dumps(action.normalized_arguments), False),
            registration, value,
        )
        permission = self._permission_from_action(action, registration.definition, run)
        current = await self._govern(
            call, action.resolved_targets, permission, run,
            effectful=action.effect.external_side_effect,
            effect_class=action.effect.effect_class,
        )
        if isinstance(current, ToolOutcome) or current.disposition is PolicyDisposition.DENY:
            return await self._settle(
                current if isinstance(current, ToolOutcome) else self._failure(
                    "prepared_action_policy_changed", ToolErrorCategory.PERMISSION,
                    "Policy no longer allows the approved prepared action.",
                    failed_precondition="current_policy_snapshot",
                    required_change="Prepare and approve a new action under current policy.",
                ), call.intent, run,
            )
        operation = PreparedOperation(
            normalized_arguments=action.normalized_arguments,
            resolved_targets=action.resolved_targets, effect=action.effect,
            preview=action.preview, replay_semantics=action.replay_semantics,
            verification_contract=action.verification_contract,
            execution_snapshot=action.execution_snapshot,
        )
        authorization = SingleUseAuthorization(
            authorization_id=f"authorization-{request.interaction_id}",
            interaction_id=request.interaction_id,
            prepared_action_id=action.action_id,
            prepared_action_hash=action.action_hash,
            actor_id=run.actor_id,
            session_id=request.session_id,
            issued_at=request.decided_at or now,
            expires_at=min(
                action.expires_at,
                request.expires_at or action.expires_at,
            ),
        )
        await self._persistence.save_authorization(authorization)
        if (request.response or {}).get("decision") == "approve_for_session":
            if not current.grantable:
                raise ValueError("Policy does not allow a reusable grant for this action")
            await self._persistence.save_reusable_grant(
                await self._create_reusable_grant(
                    action,
                    registration.definition,
                    run,
                    interaction_id=request.interaction_id,
                    created_at=request.decided_at or now,
                )
            )
        return await self._execute(
            call, operation, run, self._audit.input_digest(value),
            action=action, approval_id=request.interaction_id,
            authorization_id=authorization.authorization_id,
        )

    async def _invoke_validated(
        self,
        call: ValidatedCall,
        run: RunContext,
        *,
        preflight: _CallPreflight | None = None,
    ) -> ToolOutcome:
        intent = call.intent
        definition = call.registration.definition
        try:
            await self._propose(intent, run)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return await self._prepare_failure(
                intent, run, exc, stage="proposal",
                failed_precondition="tool_call_proposal",
            )
        try:
            unchanged = await self._unchanged_failure(call, run)
            if unchanged is not None:
                await run.events.emit(RuntimeEventType.TOOL_STALLED, {
                    "call_id": intent.call_id,
                    "tool_name": intent.tool_name,
                    "failed_precondition": unchanged.result.error.failed_precondition,
                })
                return await self._settle(unchanged, intent, run)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return await self._prepare_failure(
                intent, run, exc, stage="failed_precondition_check",
                failed_precondition="failed_precondition_history",
            )
        try:
            digest = self._audit.input_digest(call.input)
            if preflight is None:
                target_ids = await self._resolve_targets(definition, call.input, run)
            else:
                target_ids = preflight.target_ids
        except asyncio.CancelledError:
            raise
        except TargetResolutionError as exc:
            return await self._settle(
                self._failure(
                    getattr(exc, "code", "preparation_denied"),
                    ToolErrorCategory.PERMISSION,
                    getattr(exc, "safe_message", "Tool preparation was denied."),
                    repair_owner=RepairOwner.MODEL,
                    retry_policy=RetryPolicy.AFTER_INPUT_CHANGE,
                    failed_precondition="governed_preparation",
                    required_change="Change the semantic input or requested scope.",
                ), intent, run
            )
        except Exception as exc:
            return await self._prepare_failure(
                intent, run, exc, stage="permission_analysis",
                failed_precondition="permission_request_build",
            )
        try:
            prepare_context = await self._prepare_context(call, run, target_ids)
            operation = await call.registration.tool.prepare(call.input, prepare_context)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return await self._prepare_failure(
                intent, run, exc, stage="tool_prepare",
                failed_precondition="tool_prepare_contract",
            )

        if isinstance(operation, InteractionIntent):
            return await self._suspend_for_semantic_interaction(
                call, operation, run, digest
            )
        if not isinstance(operation, PreparedOperation):
            return await self._settle(
                self._failure(
                    "invalid_prepare_result", ToolErrorCategory.INTERNAL,
                    "Tool prepare returned an unsupported result.",
                    repair_owner=RepairOwner.RUNTIME,
                    failed_precondition="prepare_result_type",
                    required_change="Tool prepare must return PreparedOperation or InteractionIntent.",
                ), intent, run
            )
        try:
            permission = (
                preflight.permission
                if preflight is not None
                else await asyncio.to_thread(
                    self._permission,
                    call,
                    target_ids,
                    run,
                    read_only=not operation.effect.external_side_effect,
                )
            )
        except asyncio.CancelledError:
            raise
        except CapabilityAnalysisError as exc:
            return await self._settle(
                self._failure(
                    exc.code,
                    ToolErrorCategory.PERMISSION,
                    exc.safe_message,
                    repair_owner=RepairOwner.MODEL,
                    retry_policy=RetryPolicy.AFTER_INPUT_CHANGE,
                    failed_precondition="governed_preparation",
                    required_change="Change the semantic input or requested scope.",
                ),
                intent,
                run,
            )
        except Exception as exc:
            return await self._prepare_failure(
                intent,
                run,
                exc,
                stage="permission_analysis",
                failed_precondition="permission_request_build",
            )
        operation = self._classify_actual_effect(operation, permission)
        if operation.resolved_targets != target_ids:
            return await self._settle(
                self._failure(
                    "prepared_targets_changed", ToolErrorCategory.INTERNAL,
                    "Tool prepare changed the Runtime-resolved targets.",
                    repair_owner=RepairOwner.RUNTIME,
                    failed_precondition="runtime_owned_targets",
                    required_change="Tool prepare must preserve Runtime-resolved targets.",
                ), intent, run
            )

        decision = await self._govern(
            call,
            target_ids,
            permission,
            run,
            effectful=operation.effect.external_side_effect,
            effect_class=operation.effect.effect_class,
        )
        if isinstance(decision, ToolOutcome):
            return await self._settle(decision, intent, run)
        if not operation.effect.external_side_effect:
            return await self._execute(
                call, operation, run, digest,
                local_execution=permission.local_execution,
            )
        if decision.disposition is PolicyDisposition.DENY:
            return await self._settle(
                self._failure(
                    decision.reason_code, ToolErrorCategory.PERMISSION,
                    decision.safe_reason,
                    failed_precondition="policy_allowance",
                    required_change="The requested action or governing policy must change.",
                    repair_owner=RepairOwner.USER,
                    retry_policy=RetryPolicy.AFTER_USER_ACTION,
                ), intent, run,
            )
        if self._persistence is None:
            return await self._settle(
                self._failure(
                    "effect_requires_persistence", ToolErrorCategory.INTERNAL,
                    "Effectful Tool execution requires persistent Phase 6 state.",
                    repair_owner=RepairOwner.RUNTIME,
                    failed_precondition="prepared_action_persistence",
                    required_change="Configure Phase 6 Tool persistence.",
                ), intent, run
            )
        try:
            action = await self._freeze_action(call, operation, permission, run)
            governance = self._governance_decision(action, decision, run)
            committed = await self._persistence.prepare_effect_tool_call(
                action.session_id, action.source_call_id,
                action=action,
                decision=governance,
            )
            if not committed:
                raise RuntimeError("prepared action ToolCall CAS failed")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return await self._settle(
                self._failure(
                    "prepared_action_persistence_failed",
                    ToolErrorCategory.INTERNAL,
                    "The exact prepared action could not be persisted safely.",
                    repair_owner=RepairOwner.RUNTIME,
                    retry_policy=RetryPolicy.NEVER,
                    failed_precondition="atomic_prepared_action_persistence",
                    required_change=(
                        "Runtime persistence must be repaired before this action can run."
                    ),
                    correlation_id=f"{intent.call_id}:{type(exc).__name__}",
                ),
                intent,
                run,
            )
        if decision.disposition is PolicyDisposition.REQUIRE_APPROVAL:
            return await self._suspend_for_approval(call, action, governance, run, digest)
        grant_id = None
        if decision.reason_code == "session_grant_allowed" and self._session_authorizer:
            grant_id = await self._session_authorizer.matching_grant_id(
                definition, call.input.model_dump(mode="json"), target_ids,
                session_id=run.session_id, workspace_root=run.workspace_root,
                actor_id=run.actor_id, policy_version=permission.policy_version,
                identity_refs=permission.service_ids,
                effect_class=operation.effect.effect_class,
                tool_binding_hash=permission.tool_binding_hash,
            )
        return await self._execute(
            call, operation, run, digest, action=action, grant_id=grant_id
        )

    async def _govern(
        self, call: ValidatedCall, targets: tuple[str, ...], permission: PermissionRequest,
        run: RunContext, *, effectful: bool = True, effect_class: str | None = None,
    ) -> PolicyDecision | ToolOutcome:
        definition = call.registration.definition
        try:
            policy_decision = await self._policy.evaluate(permission)
            if policy_decision.disposition is PolicyDisposition.DENY:
                return policy_decision
            if not effectful:
                if permission.local_execution is not None:
                    session = (
                        await self._persistence.get_session(run.session_id)
                        if self._persistence is not None and run.session_id is not None
                        else None
                    )
                    if (
                        session is None
                        or session.actor_id != run.actor_id
                        or Path(session.workspace_root) != Path(run.workspace_root or "")
                        or permission.local_execution.session_id != run.session_id
                    ):
                        return self._failure(
                            "session_scope_denied",
                            ToolErrorCategory.PERMISSION,
                            "Operation is outside the frozen Session scope.",
                            repair_owner=RepairOwner.USER,
                            retry_policy=RetryPolicy.AFTER_USER_ACTION,
                            failed_precondition="session_scope",
                            required_change="The user must use a valid Session scope.",
                        )
                # A read-only command can still disclose production data.  Managed
                # host targets therefore always use the frozen Session scope gate,
                # just like effectful remote operations do.
                if (
                    definition.target_kind in (
                        ToolTargetKind.HOST_SET, ToolTargetKind.LOCATION,
                    )
                    and self._session_authorizer is not None
                ):
                    session_decision = await self._session_authorizer.authorize(
                        definition, call.input.model_dump(mode="json"), targets,
                        session_id=run.session_id, workspace_root=run.workspace_root,
                        actor_id=run.actor_id, policy_version=permission.policy_version,
                        identity_refs=permission.service_ids,
                        effect_class=effect_class,
                        tool_binding_hash=permission.tool_binding_hash,
                    )
                    if session_decision is not SessionAuthorizationDecision.ALLOW:
                        return self._failure(
                            "session_scope_denied", ToolErrorCategory.PERMISSION,
                            "Operation is outside the frozen Session scope.",
                            repair_owner=RepairOwner.USER,
                            retry_policy=RetryPolicy.AFTER_USER_ACTION,
                            failed_precondition="session_scope",
                            required_change="The user must expand the Session scope.",
                        )
                return policy_decision
            session_decision = (
                await self._session_authorizer.authorize(
                    definition, call.input.model_dump(mode="json"), targets,
                    session_id=run.session_id, workspace_root=run.workspace_root,
                    actor_id=run.actor_id, policy_version=permission.policy_version,
                    identity_refs=permission.service_ids,
                    effect_class=effect_class,
                    tool_binding_hash=permission.tool_binding_hash,
            ) if self._session_authorizer else None
            )
            if session_decision is SessionAuthorizationDecision.ALLOW:
                grant_id = await self._session_authorizer.matching_grant_id(
                    definition, call.input.model_dump(mode="json"), targets,
                    session_id=run.session_id, workspace_root=run.workspace_root,
                    actor_id=run.actor_id, policy_version=permission.policy_version,
                    identity_refs=permission.service_ids,
                    effect_class=effect_class,
                    tool_binding_hash=permission.tool_binding_hash,
                ) if self._session_authorizer else None
                if grant_id is None:
                    if (
                        permission.protocol is CapabilityProtocol.LOCAL_SHELL
                        and policy_decision.disposition
                        is PolicyDisposition.REQUIRE_APPROVAL
                    ):
                        return policy_decision
                    return PolicyDecision(
                        PolicyDisposition.ALLOW,
                        "session_scope_allowed",
                        "The frozen Full-auto Session scope allows this operation.",
                        matched_rule_ids=("session:scope",),
                    )
                if (
                    policy_decision.disposition is PolicyDisposition.ALLOW
                    or (
                        policy_decision.disposition is PolicyDisposition.REQUIRE_APPROVAL
                        and policy_decision.grantable
                    )
                ):
                    return PolicyDecision(
                        PolicyDisposition.ALLOW,
                        "session_grant_allowed",
                        "A matching reusable Session grant allows this operation under current Policy.",
                        matched_rule_ids=(f"session:grant:{grant_id}",),
                        grantable=policy_decision.grantable,
                    )
                return policy_decision
            if session_decision is SessionAuthorizationDecision.ASK:
                if targets:
                    return PolicyDecision(
                        PolicyDisposition.REQUIRE_APPROVAL,
                        "remote_effect_approval_required",
                        "Every remote effect requires a one-time approval.",
                        matched_rule_ids=("session:remote-scope",),
                        grantable=False,
                    )
                if policy_decision.disposition is PolicyDisposition.REQUIRE_APPROVAL:
                    return policy_decision
                return PolicyDecision(
                    PolicyDisposition.REQUIRE_APPROVAL,
                    "session_effect_approval_required",
                    "The exact frozen effect requires approval.",
                    matched_rule_ids=("session:scope",),
                )
            if session_decision is SessionAuthorizationDecision.DENY:
                return self._failure(
                    "session_scope_denied", ToolErrorCategory.PERMISSION,
                    "Operation is outside the frozen Session scope.",
                    repair_owner=RepairOwner.USER,
                    retry_policy=RetryPolicy.AFTER_USER_ACTION,
                    failed_precondition="session_scope",
                    required_change="The user must expand the Session scope.",
                )
            return policy_decision
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return self._failure(
                "policy_evaluation_failed", ToolErrorCategory.INTERNAL,
                "Tool policy evaluation failed closed.",
                repair_owner=RepairOwner.RUNTIME,
                failed_precondition="policy_evaluation",
                required_change="Restore policy evaluation before retrying.",
                correlation_id=f"{call.intent.call_id}:{type(exc).__name__}",
            )

    @staticmethod
    def _classify_actual_effect(
        operation: PreparedOperation,
        permission: PermissionRequest,
    ) -> PreparedOperation:
        execution = permission.local_execution
        if execution is None:
            return operation
        actual_effect = local_actual_effect(execution)
        return operation.model_copy(
            update={
                "effect": operation.effect.model_copy(
                    update={
                        "effect_class": actual_effect,
                        "external_side_effect": actual_effect != "read",
                        "reversible": False,
                    }
                )
            }
        )

    async def _freeze_action(
        self, call: ValidatedCall, operation: PreparedOperation,
        permission: PermissionRequest, run: RunContext,
    ) -> PreparedAction:
        if run.session_id is None or run.session_revision is None or self._persistence is None:
            raise RuntimeError("PreparedAction requires a persistent Session")
        session = await self._persistence.get_session(run.session_id)
        if session is None:
            raise RuntimeError("PreparedAction Session is missing")
        context = await self._prepare_context(call, run, operation.resolved_targets)
        clauses = tuple(
            json.loads(json.dumps(asdict(item), ensure_ascii=False))
            for item in permission.clauses
        )
        return self._prepared_actions.create(
            actor_id=run.actor_id, session_id=run.session_id,
            session_scope_revision=session.scope_revision,
            config_revision=session.config_revision,
            environment_id=run.spec.environment_id,
            root_user_message_id=context.root_user_message_id,
            source_run_id=run.run_id, source_call_id=call.intent.call_id,
            requested_by="model" if call.intent.requested_by_model else "runtime",
            tool_name=call.intent.tool_name,
            risk=call.registration.definition.risk.value,
            tool_version="1",
            tool_schema_hash=call.registration.definition.schema_hash,
            tool_binding_hash=call.registration.binding_hash,
            parser_id=permission.parser_id, parser_version=permission.parser_version,
            executor_version=permission.executor_version, adapter_version=None,
            normalized_arguments=operation.normalized_arguments,
            resolved_targets=operation.resolved_targets, workspace_root=run.workspace_root,
            identity_refs=permission.service_ids,
            inventory_snapshot_id=permission.inventory_snapshot_id,
            execution_snapshot=(
                operation.execution_snapshot
                if operation.execution_snapshot is not None
                else LocalExecutionSnapshot(execution=permission.local_execution)
                if permission.local_execution is not None
                else NoExecutionSnapshot()
            ),
            effect=operation.effect, preview=operation.preview,
            verification_contract=operation.verification_contract,
            replay_semantics=operation.replay_semantics, idempotency_key=None,
            policy_snapshot=PolicySnapshot(
                policy_version=permission.policy_version,
                config_revision=session.config_revision,
                session_scope_revision=session.scope_revision,
                capability_clauses=clauses, rule_set_refs=(),
            ),
        )

    def _governance_decision(
        self, action: PreparedAction, decision: PolicyDecision, run: RunContext
    ) -> GovernanceDecision:
        source = (
            "session_grant" if decision.reason_code == "session_grant_allowed"
            else "full_auto" if decision.reason_code == "session_scope_allowed"
            else "policy"
        )
        return GovernanceDecision(
            decision_id=f"decision-{uuid4().hex}",
            prepared_action_id=action.action_id,
            prepared_action_hash=action.action_hash,
            disposition=("ask" if decision.disposition is PolicyDisposition.REQUIRE_APPROVAL
                         else "deny" if decision.disposition is PolicyDisposition.DENY else "allow"),
            reason_code=decision.reason_code, matched_rule_ids=decision.matched_rule_ids,
            grantable=decision.grantable,
            authorization_source=source, evaluated_at=datetime.now(timezone.utc),
        )

    async def _create_reusable_grant(
        self, action: PreparedAction, definition: ToolDefinition, run: RunContext,
        *, interaction_id: str, created_at: datetime,
    ) -> ReusableGrant:
        if self._persistence is None:
            raise RuntimeError("Session grant requires persistent Phase 6 state")
        session = await self._persistence.get_session(action.session_id)
        if session is None or session.actor_id != run.actor_id:
            raise RuntimeError("Session grant scope changed before persistence")
        paths = tuple(sorted(_grant_paths(action.normalized_arguments)))
        return ReusableGrant(
            grant_id=f"grant-{interaction_id}",
            actor_id=run.actor_id,
            session_id=action.session_id,
            tool_name=action.tool_name,
            tool_schema_hash=action.tool_schema_hash,
            tool_binding_hash=action.tool_binding_hash,
            operation_family=definition.operation_family,
            workspace_root=action.workspace_root,
            path_scope=paths,
            machine_scope=tuple(sorted(action.resolved_targets)),
            identity_refs=tuple(sorted(action.identity_refs)),
            effect_class=action.effect.effect_class,
            policy_version=action.policy_snapshot.policy_version,
            config_revision=action.config_revision,
            session_scope_revision=action.session_scope_revision,
            created_at=created_at,
            expires_at=created_at + timedelta(hours=1),
        )

    async def _suspend_for_semantic_interaction(
        self, call: ValidatedCall, intent: InteractionIntent, run: RunContext, digest: str
    ) -> ToolOutcome:
        if self._interactions is None or self._persistence is None or run.session_id is None:
            return await self._settle(
                self._failure(
                    "interaction_requires_session", ToolErrorCategory.INTERNAL,
                    "User interaction requires persistent Session state.",
                    repair_owner=RepairOwner.RUNTIME,
                    failed_precondition="interaction_persistence",
                    required_change="Configure a persistent Session.",
                ), call.intent, run
            )
        root = (await self._prepare_context(call, run, ())).root_user_message_id
        request = self._interactions.create(
            kind=InteractionKind(intent.kind), session_id=run.session_id,
            root_user_message_id=root, source_run_id=run.run_id,
            source_call_id=call.intent.call_id, requested_actor_id=run.actor_id,
            response_schema=intent.response_schema,
            safe_payload={"prompt": intent.prompt, "choices": list(intent.choices),
                          "model_projection_fields": list(intent.model_projection_fields)},
        )
        await self._persistence.save_interaction(request)
        await self._persistence.bind_interaction(
            run.session_id, call.intent.call_id, interaction_id=request.interaction_id
        )
        await run.events.emit(RuntimeEventType.USER_INPUT_REQUESTED, {
            "interaction_id": request.interaction_id, "call_id": call.intent.call_id,
        })
        return ToolOutcome(ToolResult.success("Waiting for user interaction."), request)

    async def _suspend_for_approval(
        self, call: ValidatedCall, action: PreparedAction,
        decision: GovernanceDecision, run: RunContext, digest: str,
    ) -> ToolOutcome:
        assert self._interactions and self._persistence and run.session_id
        request = self._interactions.create(
            kind=InteractionKind.APPROVAL, session_id=run.session_id,
            root_user_message_id=action.root_user_message_id,
            source_run_id=run.run_id, source_call_id=call.intent.call_id,
            requested_actor_id=run.actor_id,
            prepared_action_id=action.action_id,
            prepared_action_hash=action.action_hash,
            response_schema={"type": "object", "required": ["decision"],
                             "properties": {"decision": {"enum": (
                                 ["approve_once", "approve_for_session", "reject"]
                                 if decision.grantable else ["approve_once", "reject"]
                             )}}},
            safe_payload={
                "preview": action.preview.model_dump(mode="json"),
                "reason_code": decision.reason_code,
                "prepared_action": {
                    "action_id": action.action_id,
                    "action_hash": action.action_hash,
                    "tool_name": action.tool_name,
                    "risk": action.risk,
                    "targets": list(action.resolved_targets),
                    "workspace_root": action.workspace_root,
                    "preview": action.preview.model_dump(mode="json"),
                    "effect": action.effect.model_dump(mode="json"),
                    "verification": {
                        "required": action.verification_contract.required,
                        "owner": action.verification_contract.owner,
                        "method": action.verification_contract.method,
                        "target_refs": list(action.verification_contract.target_refs),
                    },
                },
            },
        )
        await self._persistence.save_interaction(request)
        await self._persistence.bind_interaction(
            run.session_id, call.intent.call_id, interaction_id=request.interaction_id
        )
        await self._audit.append(
            AuditEvent.AWAITING_APPROVAL, call.intent, run, action.resolved_targets, digest,
            prepared_action_id=action.action_id,
            prepared_action_hash=action.action_hash,
        )
        await run.events.emit(RuntimeEventType.APPROVAL_REQUESTED, {
            "interaction_id": request.interaction_id,
            "prepared_action_id": action.action_id,
            "prepared_action_hash": action.action_hash,
            "expires_at": request.expires_at.isoformat() if request.expires_at else "",
        })
        return ToolOutcome(ToolResult.success("Exact prepared action is waiting for approval."), request)

    async def _execute(
        self, call: ValidatedCall, operation: PreparedOperation, run: RunContext,
        digest: str, *, action: PreparedAction | None = None,
        approval_id: str | None = None,
        authorization_id: str | None = None,
        grant_id: str | None = None,
        local_execution: FrozenLocalExecution | None = None,
    ) -> ToolOutcome:
        dispatch_token = f"dispatch-{uuid4().hex}"
        operation_call_id = f"op-{uuid4().hex}"
        action_id = action.action_id if action else None
        action_hash = action.action_hash if action else None
        recovered_claim = None
        if (
            authorization_id is not None
            and self._persistence is not None
            and run.session_id is not None
        ):
            calls = await self._persistence.list_tool_calls(run.session_id)
            recovered_claim = next(
                (
                    item for item in calls
                    if item.source_call_id == call.intent.call_id
                    and item.status is ToolCallStatus.RUNNING
                    and item.dispatch_phase is DispatchPhase.CLAIMED
                    and item.authorization_id == authorization_id
                    and item.approval_id == approval_id
                    and item.prepared_action_id == action_id
                    and item.prepared_action_hash == action_hash
                ),
                None,
            )
            if recovered_claim is not None:
                assert recovered_claim.dispatch_token is not None
                dispatch_token = recovered_claim.dispatch_token
                operation_call_id = recovered_claim.operation_call_id or operation_call_id
        if authorization_id is not None and recovered_claim is None:
            authorized = await self._audit.append(
                AuditEvent.AUTHORIZED, call.intent, run, operation.resolved_targets, digest,
                prepared_action_id=action_id,
                prepared_action_hash=action_hash,
                approval_id=approval_id,
                authorization_id=authorization_id,
            )
            if not authorized:
                return await self._settle(
                    self._failure(
                        "authorized_audit_failed", ToolErrorCategory.INTERNAL,
                        "The authorization audit record could not be committed.",
                        repair_owner=RepairOwner.RUNTIME,
                        retry_policy=RetryPolicy.NEVER,
                        failed_precondition="authorized_audit_committed",
                        required_change="Repair the audit sink before creating a new approval.",
                        correlation_id=f"{call.intent.call_id}:authorized-audit",
                    ), call.intent, run,
                )
        if self._transitions is not None and run.session_id is not None:
            if recovered_claim is not None:
                claimed = True
            elif authorization_id is not None:
                assert approval_id is not None and action_id is not None and action_hash is not None
                claimed = await self._transitions.consume_authorization_and_mark_running(
                    run.session_id, call.intent.call_id,
                    authorization_id=authorization_id,
                    interaction_id=approval_id,
                    prepared_action_id=action_id,
                    prepared_action_hash=action_hash,
                    actor_id=run.actor_id,
                    operation_run_id=run.run_id,
                    operation_call_id=operation_call_id,
                    dispatch_token=dispatch_token,
                )
            else:
                claimed = await self._transitions.mark_tool_call_running(
                    run.session_id, call.intent.call_id,
                    operation_run_id=run.run_id, operation_call_id=operation_call_id,
                    dispatch_token=dispatch_token,
                    grant_id=grant_id,
                    effect_kind=operation.effect.effect_class,
                )
            if not claimed:
                return await self._settle(
                    self._failure(
                        "tool_call_claim_conflict", ToolErrorCategory.INTERNAL,
                        "The authoritative ToolCall could not be claimed.",
                        repair_owner=RepairOwner.RUNTIME,
                        failed_precondition="tool_call_cas",
                        required_change=(
                            "Create a new approval if the single-use authorization was already "
                            "consumed; otherwise reload the authoritative ToolCall."
                        ),
                    ), call.intent, run,
                )
        started = await self._audit.append(
            AuditEvent.STARTED, call.intent, run, operation.resolved_targets, digest,
            prepared_action_id=action_id,
            prepared_action_hash=action_hash,
            approval_id=approval_id,
            authorization_id=authorization_id,
        )
        if not started:
            return await self._settle(
                self._failure(
                    "execution_started_audit_failed", ToolErrorCategory.INTERNAL,
                    "The execution-start audit record could not be committed.",
                    repair_owner=RepairOwner.RUNTIME,
                    retry_policy=RetryPolicy.NEVER,
                    failed_precondition="execution_started_audit_committed",
                    required_change="Repair the audit sink before creating a new action.",
                    correlation_id=f"{call.intent.call_id}:started-audit",
                ), call.intent, run,
            )
        if self._transitions is not None and run.session_id is not None:
            if not await self._transitions.mark_adapter_started(
                run.session_id, call.intent.call_id, dispatch_token=dispatch_token
            ):
                return await self._settle(
                    self._failure(
                        "adapter_start_cas_conflict", ToolErrorCategory.INTERNAL,
                        "Adapter dispatch could not be recorded.",
                        repair_owner=RepairOwner.RUNTIME,
                        retry_policy=RetryPolicy.NEVER,
                        failed_precondition="adapter_started_cas",
                        required_change="Reconcile the claimed call; do not replay it.",
                    ), call.intent, run,
                )
        try:
            execution_root = (
                action.root_user_message_id
                if action is not None
                else (await self._prepare_context(
                    call, run, operation.resolved_targets
                )).root_user_message_id
            )
            execution = await self._executor.execute(
                call.registration, call.input, operation.resolved_targets, run,
                intent=call.intent,
                prepared_action_id=action.action_id if action else None,
                prepared_action_hash=action.action_hash if action else None,
                dispatch_token=dispatch_token, approval_id=approval_id,
                authorization_id=authorization_id,
                root_user_message_id=execution_root,
                local_execution=(
                    action.execution_snapshot.execution
                    if action is not None
                    and isinstance(action.execution_snapshot, LocalExecutionSnapshot)
                    else local_execution
                    if action is None
                    else None
                ),
                execution_snapshot=action.execution_snapshot if action is not None else None,
            )
        except asyncio.CancelledError:
            if action is not None:
                await self._settle_unknown(call.intent, run, "adapter_cancelled_after_start")
            raise
        if execution.error is not None:
            if action is not None:
                return await self._reconcile_unknown_effect(
                    call,
                    operation,
                    action,
                    run,
                    dispatch_token,
                    execution.error.code,
                    execution.error,
                    execution.timing,
                )
            outcome = ToolOutcome(ToolResult.failed(execution.error, timing=execution.timing))
            verification = None
        else:
            assert execution.output is not None
            processed = self._outputs.validate(
                execution.output, call.registration.definition, execution.timing
            )
            if isinstance(processed, ToolOutcome):
                outcome = processed
                verification = None
            else:
                assert isinstance(processed, ProcessedHandlerOutput)
                outcome = ToolOutcome(await self._outputs.build_result(
                    call.intent, operation.resolved_targets, processed.output,
                    execution.timing, run, call.registration.definition,
                    operation.normalized_arguments,
                ))
                verification = processed.output.verification
        if action is not None:
            return await self._settle_effect(
                outcome, call.intent, run, action, dispatch_token, verification
            )
        return await self._settle(outcome, call.intent, run)

    async def _reconcile_unknown_effect(
        self,
        call: ValidatedCall,
        operation: PreparedOperation,
        action: PreparedAction,
        run: RunContext,
        dispatch_token: str,
        code: str,
        error: ToolErrorInfo,
        timing: ToolTiming,
    ) -> ToolOutcome:
        """Run a Tool's declared observation-only reconciliation before settling unknown."""

        if run.session_id is None:
            return await self._settle_unknown(call.intent, run, code, error)
        try:
            reconciliation = await call.registration.tool.reconcile(
                operation,
                ReconcileContext(
                    run_id=run.run_id,
                    session_id=run.session_id,
                    source_call_id=call.intent.call_id,
                    correlation_id=f"{call.intent.call_id}:reconcile:{code}",
                ),
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            return await self._settle_unknown(call.intent, run, code, error)
        if reconciliation.effect_state != "known" or reconciliation.output is None:
            return await self._settle_unknown(call.intent, run, code, error)
        processed = self._outputs.validate(
            reconciliation.output,
            call.registration.definition,
            timing,
        )
        if isinstance(processed, ToolOutcome):
            return await self._settle_unknown(call.intent, run, code, error)
        outcome = ToolOutcome(await self._outputs.build_result(
            call.intent,
            operation.resolved_targets,
            processed.output,
            timing,
            run,
            call.registration.definition,
            operation.normalized_arguments,
        ))
        return await self._settle_effect(
            outcome,
            call.intent,
            run,
            action,
            dispatch_token,
            processed.output.verification,
        )

    async def _settle_unknown(
        self, intent: ToolCallIntent, run: RunContext, code: str,
        error: ToolErrorInfo | None = None,
    ) -> ToolOutcome:
        outcome = ToolOutcome(ToolResult.failed(error or ToolErrorInfo(
            code=code, category=ToolErrorCategory.INTERNAL,
            safe_message="The effect may have started but no deterministic receipt was committed.",
            failed_precondition="known_effect_state", repair_owner=RepairOwner.RUNTIME,
            retry_policy=RetryPolicy.NEVER,
            required_change="Reconcile the prepared action or inspect external state; do not replay.",
        )))
        run.usage.record_tool(latency_ms=outcome.result.timing.duration_ms)
        if self._transitions is not None and run.session_id is not None:
            await self._transitions.finish_tool_call(
                run.session_id, intent.call_id, status=ToolCallStatus.UNKNOWN,
                result=None, error=self._error_payload(outcome.result.error),
                artifact_ids=(),
            )
        return outcome

    async def _settle_effect(
        self, outcome: ToolOutcome, intent: ToolCallIntent, run: RunContext,
        action: PreparedAction, dispatch_token: str, verification,
    ) -> ToolOutcome:
        if self._persistence is None or run.session_id is None:
            raise RuntimeError("effect finalization requires Phase 6 persistence")
        now = datetime.now(timezone.utc)
        result_payload = {
            "status": outcome.result.status.value,
            "summary": outcome.result.summary,
            "data": dict(outcome.result.data),
            "presentation": (
                outcome.result.presentation.model_dump(mode="json")
                if outcome.result.presentation is not None else None
            ),
        }
        error_payload = (
            self._error_payload(outcome.result.error)
            if outcome.result.error is not None else None
        )
        receipt = ToolReceipt(
            receipt_id=f"receipt-{uuid4().hex}",
            prepared_action_id=action.action_id,
            prepared_action_hash=action.action_hash,
            source_call_id=intent.call_id, dispatch_token=dispatch_token,
            result_status=outcome.result.status,
            result_digest=hashlib.sha256(json.dumps(
                result_payload, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")).hexdigest(),
            evidence_refs=outcome.result.artifact_refs, committed_at=now,
        )
        disposition = (
            VerificationDisposition(verification.disposition)
            if verification is not None else VerificationDisposition.UNAVAILABLE
        )
        fact = VerificationFact(
            fact_id=f"verification-{uuid4().hex}",
            contract_id=action.verification_contract.contract_id,
            prepared_action_id=action.action_id,
            prepared_action_hash=action.action_hash,
            source_call_id=intent.call_id, disposition=disposition,
            observed_at=now, evidence_refs=outcome.result.artifact_refs,
            safe_summary=(verification.safe_summary if verification is not None
                          else "The Tool returned no deterministic verification result."),
        )
        status = {
            ToolStatus.SUCCESS: ToolCallStatus.SUCCEEDED,
            ToolStatus.PARTIAL: ToolCallStatus.PARTIAL,
            ToolStatus.DENIED: ToolCallStatus.DENIED,
            ToolStatus.CANCELLED: ToolCallStatus.CANCELLED,
        }.get(outcome.result.status, ToolCallStatus.FAILED)
        projected_data = dict(outcome.result.data)
        projected_data["_fleetops"] = {
            "prepared_action_id": action.action_id,
            "prepared_action_hash": action.action_hash,
            "receipt_id": receipt.receipt_id,
            "verification_fact_id": fact.fact_id,
            "verification_contract_id": fact.contract_id,
        }
        outcome = ToolOutcome(replace(outcome.result, data=projected_data))
        result_payload = {
            "status": outcome.result.status.value,
            "summary": outcome.result.summary,
            "data": projected_data,
            "presentation": (
                outcome.result.presentation.model_dump(mode="json")
                if outcome.result.presentation is not None else None
            ),
        }
        receipt = receipt.model_copy(update={
            "result_digest": hashlib.sha256(json.dumps(
                result_payload, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")).hexdigest()
        })
        committed = await self._persistence.finalize_effect_tool_call(
            run.session_id, intent.call_id, status=status, result=result_payload,
            error=error_payload, artifact_ids=outcome.result.artifact_refs,
            receipt=receipt, verification_fact=fact,
        )
        if not committed:
            return await self._settle_unknown(intent, run, "effect_finalization_cas_conflict")
        run.usage.record_tool(latency_ms=outcome.result.timing.duration_ms)
        await run.events.emit(RuntimeEventType.TOOL_COMPLETED, {
            "call_id": intent.call_id, "tool_name": intent.tool_name,
            "status": outcome.result.status.value,
            "receipt_id": receipt.receipt_id,
            "verification_fact_id": fact.fact_id,
        })
        return outcome

    async def _settle(
        self, outcome: ToolOutcome, intent: ToolCallIntent, run: RunContext
    ) -> ToolOutcome:
        run.usage.record_tool(latency_ms=outcome.result.timing.duration_ms)
        if outcome.interaction is not None:
            return outcome
        if self._transitions is not None and run.session_id is not None:
            status = {
                ToolStatus.SUCCESS: ToolCallStatus.SUCCEEDED,
                ToolStatus.PARTIAL: ToolCallStatus.PARTIAL,
                ToolStatus.DENIED: ToolCallStatus.DENIED,
                ToolStatus.CANCELLED: ToolCallStatus.CANCELLED,
            }.get(outcome.result.status, ToolCallStatus.FAILED)
            error = None
            if outcome.result.error is not None:
                error = self._error_payload(outcome.result.error)
            await self._transitions.finish_tool_call(
                run.session_id, intent.call_id, status=status,
                result={"status": outcome.result.status.value,
                        "summary": outcome.result.summary,
                        "data": dict(outcome.result.data),
                        "presentation": (
                            outcome.result.presentation.model_dump(mode="json")
                            if outcome.result.presentation is not None else None
                        )},
                error=error, artifact_ids=outcome.result.artifact_refs,
            )
        await run.events.emit(RuntimeEventType.TOOL_COMPLETED, {
            "call_id": intent.call_id, "tool_name": intent.tool_name,
            "status": outcome.result.status.value,
            "error_code": outcome.result.error.code if outcome.result.error else None,
            "evidence_refs": list(outcome.result.artifact_refs),
        })
        return outcome

    async def _early_failure(
        self, intent: ToolCallIntent, run: RunContext, outcome: ToolOutcome
    ) -> ToolOutcome:
        await self._propose(intent, run)
        return await self._settle(outcome, intent, run)

    async def _propose(self, intent: ToolCallIntent, run: RunContext) -> None:
        run.cancellation.raise_if_cancelled()
        run.budget.check_wall_time()
        run.budget.consume_tool_call()
        await run.events.emit(RuntimeEventType.TOOL_PROPOSED, {
            "call_id": intent.call_id, "tool_name": intent.tool_name,
            "requested_by_model": intent.requested_by_model,
        })

    def _validate(self, intent: ToolCallIntent, run: RunContext) -> ValidatedCall | ToolOutcome:
        if intent.tool_name not in run.spec.tool_names:
            return self._failure(
                "tool_not_visible", ToolErrorCategory.PERMISSION,
                "Tool is not visible in this run.",
                failed_precondition="visible_toolset",
                required_change="Choose a Tool in the current Tool registry snapshot.",
            )
        registration = self._registry.resolve(intent.tool_name)
        if registration is None:
            return self._failure(
                "tool_not_found", ToolErrorCategory.VALIDATION,
                "Tool is not registered.", failed_precondition="registered_tool",
                required_change="Choose a registered Tool.",
            )
        if self._plugin_availability is not None:
            availability = self._plugin_availability.availability(
                registration.owner_plugin_id
            )
            if availability is None or availability.status != "ready":
                return self._failure(
                    "plugin_unavailable",
                    ToolErrorCategory.INTERNAL,
                    "This Tool's capability provider is temporarily unavailable.",
                    failed_precondition="plugin_ready",
                    repair_owner=RepairOwner.RUNTIME,
                    retry_policy=RetryPolicy.AFTER_FACT_CHANGE,
                    required_change="Retry only after the runtime reports the provider ready.",
                )
        try:
            raw = json.loads(intent.arguments_json)
            if not isinstance(raw, dict):
                raise TypeError
            value = registration.definition.input_model.model_validate(raw)
        except (json.JSONDecodeError, TypeError):
            return self._failure(
                "invalid_json", ToolErrorCategory.VALIDATION,
                "Tool arguments must be one JSON object.",
                failed_precondition="valid_json_object",
                required_change="Rewrite arguments as one valid JSON object.",
            )
        except ValidationError as exc:
            issues = tuple(
                ToolValidationIssue(
                    code=str(item["type"]), path=tuple(item["loc"]),
                    message=str(item["msg"])[:256],
                    correction="Correct this field to match the Tool schema.",
                ) for item in exc.errors(include_url=False, include_input=False)[:5]
            )
            return ToolOutcome(ToolResult.failed(ToolErrorInfo(
                code="invalid_arguments", category=ToolErrorCategory.VALIDATION,
                safe_message="Tool arguments failed validation.",
                failed_precondition="tool_input_schema",
                repair_owner=RepairOwner.MODEL,
                retry_policy=RetryPolicy.AFTER_INPUT_CHANGE,
                required_change="Change the reported fields before retrying.", issues=issues,
            )))
        return ValidatedCall(intent, registration, value)

    async def _unchanged_failure(
        self, call: ValidatedCall, run: RunContext
    ) -> ToolOutcome | None:
        if self._persistence is None or run.session_id is None:
            return None
        calls = await self._persistence.list_tool_calls(run.session_id)
        current_index = next(
            (index for index, item in enumerate(calls)
             if item.source_call_id == call.intent.call_id),
            None,
        )
        if current_index is None:
            return None
        current = calls[current_index]
        current_arguments = json.dumps(
            call.input.model_dump(mode="json"),
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        )
        for index in range(current_index - 1, -1, -1):
            previous = calls[index]
            if previous.root_user_message_id != current.root_user_message_id:
                break
            if previous.tool_name != call.intent.tool_name or previous.error is None:
                continue
            previous_arguments = json.dumps(
                dict(previous.arguments),
                ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            )
            retry_policy = previous.error.get("retry_policy")
            if retry_policy == RetryPolicy.AFTER_INPUT_CHANGE.value:
                unchanged = previous_arguments == current_arguments
            elif retry_policy == RetryPolicy.AFTER_FACT_CHANGE.value:
                unchanged = not any(
                    item.status is ToolCallStatus.SUCCEEDED
                    for item in calls[index + 1:current_index]
                )
            else:
                continue
            if not unchanged:
                return None
            return self._failure(
                "unchanged_failed_precondition",
                ToolErrorCategory.VALIDATION,
                "The previous failed precondition has not changed.",
                failed_precondition=str(
                    previous.error.get("failed_precondition") or "unknown"
                ),
                repair_owner=RepairOwner.MODEL,
                retry_policy=RetryPolicy(retry_policy),
                required_change=str(
                    previous.error.get("required_change")
                    or "Change the required input or establish a newer fact."
                ),
                fact_ref=(str(previous.error["fact_ref"])
                          if previous.error.get("fact_ref") is not None else None),
                observed_version=(str(previous.error["observed_version"])
                                  if previous.error.get("observed_version") is not None else None),
            )
        return None

    async def _resolve_targets(
        self, definition: ToolDefinition, value: BaseModel, run: RunContext
    ) -> tuple[str, ...]:
        if run.spec.environment_id != self._environment_id:
            raise TargetResolutionError("Tool environment is not in inventory")
        if definition.target_kind is ToolTargetKind.NONE:
            return ()
        if definition.target_kind is ToolTargetKind.ENVIRONMENT:
            return (f"environment:{self._environment_id}",)
        targets = await self._targets.resolve(TargetResolutionRequest(
            environment_id=run.spec.environment_id, validated_input=value
        ))
        if definition.target_kind is ToolTargetKind.LOCATION and not targets:
            return ()
        if not targets or len(set(targets)) != len(targets):
            raise TargetResolutionError("Tool target set is empty or unstable")
        return targets

    def _permission(
        self,
        call: ValidatedCall,
        targets: tuple[str, ...],
        run: RunContext,
        *,
        read_only: bool | None = None,
    ) -> PermissionRequest:
        definition = call.registration.definition
        return self._permission_requests.build(
            actor_id=run.actor_id, environment_id=run.spec.environment_id,
            protocol=definition.protocol, target_ids=targets, validated_input=call.input,
            read_only=definition.read_only if read_only is None else read_only,
            risk=definition.risk.value,
            timeout_seconds=definition.timeout_seconds,
            concurrency_safe=definition.concurrency_safe, tool_name=definition.name,
            tool_schema_hash=definition.schema_hash,
            tool_binding_hash=call.registration.binding_hash,
            workspace_root=run.workspace_root,
            session_id=run.session_id, source_run_id=run.run_id,
            source_call_id=call.intent.call_id,
        )

    @staticmethod
    def _permission_from_action(
        action: PreparedAction, definition: ToolDefinition, run: RunContext
    ) -> PermissionRequest:
        clauses = tuple(
            CapabilityClause(
                stage=(PlanStage(item["stage"]) if item.get("stage") else None),
                batch_id=item.get("batch_id"),
                step_id=item.get("step_id"),
                target_id=item.get("target_id"),
                effect_class=EffectClass(item["effect_class"]),
                normalized_pattern=str(item["normalized_pattern"]),
                path_scope=tuple(str(path) for path in item.get("path_scope", ())),
                timeout_seconds=float(item["timeout_seconds"]),
                working_directory=item.get("working_directory"),
                model_declared_purpose=item.get("model_declared_purpose"),
            )
            for item in action.policy_snapshot.capability_clauses
        )
        paths = tuple(
            dict.fromkeys(path for clause in clauses for path in clause.path_scope)
        )
        resources = [ResourceRef(ResourceKind.ENVIRONMENT, action.environment_id)]
        resources.extend(ResourceRef(ResourceKind.HOST, item) for item in action.resolved_targets)
        resources.extend(ResourceRef(ResourceKind.SERVICE, item) for item in action.identity_refs)
        resources.extend(ResourceRef(ResourceKind.PATH, item) for item in paths)
        local_execution = (
            action.execution_snapshot.execution
            if isinstance(action.execution_snapshot, LocalExecutionSnapshot)
            else None
        )
        return PermissionRequest(
            actor_id=run.actor_id,
            environment_id=action.environment_id,
            protocol=definition.protocol,
            resources=tuple(resources),
            target_ids=action.resolved_targets,
            clauses=clauses,
            risk=definition.risk.value,
            target_count=len(action.resolved_targets),
            concurrency_safe=definition.concurrency_safe,
            tool_name=action.tool_name,
            tool_schema_hash=action.tool_schema_hash,
            tool_binding_hash=action.tool_binding_hash,
            parser_id=action.parser_id,
            parser_version=action.parser_version,
            policy_version=action.policy_snapshot.policy_version,
            executor_version=action.executor_version,
            service_ids=action.identity_refs,
            inventory_snapshot_id=action.inventory_snapshot_id,
            workspace_root=action.workspace_root,
            local_execution=local_execution,
        )

    async def _prepare_context(
        self, call: ValidatedCall, run: RunContext, targets: tuple[str, ...]
    ) -> ToolPrepareContext:
        root = call.intent.call_id
        if self._persistence is not None and run.session_id is not None:
            calls = await self._persistence.list_tool_calls(run.session_id)  # type: ignore[attr-defined]
            record = next((item for item in calls if item.source_call_id == call.intent.call_id), None)
            if record is not None:
                root = record.root_user_message_id
        return ToolPrepareContext(
            actor_id=run.actor_id, session_id=run.session_id or run.run_id,
            root_user_message_id=root, source_run_id=run.run_id,
            source_call_id=call.intent.call_id,
            environment_id=run.spec.environment_id,
            workspace_root=run.workspace_root, resolved_targets=targets,
            project_access=run.project_access,
        )

    def _failure(
        self, code: str, category: ToolErrorCategory, message: str, *,
        failed_precondition: str, required_change: str,
        repair_owner: RepairOwner = RepairOwner.MODEL,
        retry_policy: RetryPolicy = RetryPolicy.AFTER_INPUT_CHANGE,
        correlation_id: str | None = None,
        fact_ref: str | None = None,
        observed_version: str | None = None,
        stage: str | None = None,
    ) -> ToolOutcome:
        error = ToolErrorInfo(
            code=code, category=category, safe_message=self._redactor.redact(message),
            failed_precondition=failed_precondition, repair_owner=repair_owner,
            retry_policy=retry_policy, required_change=required_change,
            fact_ref=fact_ref, observed_version=observed_version,
            correlation_id=correlation_id,
            stage=stage,
        )
        result = ToolResult.denied(error) if category is ToolErrorCategory.PERMISSION else ToolResult.failed(error)
        return ToolOutcome(result)

    @staticmethod
    def _error_payload(error: ToolErrorInfo) -> dict[str, object]:
        return {
            "code": error.code, "category": error.category.value,
            "safe_message": error.safe_message,
            "failed_precondition": error.failed_precondition,
            "repair_owner": error.repair_owner.value,
            "retry_policy": error.retry_policy.value,
            "required_change": error.required_change,
            "fact_ref": error.fact_ref, "observed_version": error.observed_version,
            "correlation_id": error.correlation_id,
            "stage": error.stage,
        }

    async def _prepare_failure(
        self,
        intent: ToolCallIntent,
        run: RunContext,
        exc: Exception,
        *,
        stage: str,
        failed_precondition: str,
    ) -> ToolOutcome:
        exception_type = type(exc).__name__
        detail = self._redactor.redact(str(exc)).strip()
        correlation_id = f"{intent.call_id}:{stage}:{exception_type}"
        await run.events.emit(RuntimeEventType.TOOL_PREPARATION_FAILED, {
            "call_id": intent.call_id,
            "tool_name": intent.tool_name,
            "stage": stage,
            "exception_type": exception_type,
            "exception_message": detail[:512],
            "correlation_id": correlation_id,
        })
        summary = f"Tool preparation failed during {stage}."
        if detail:
            summary += f" Runtime detail: {detail[:256]}"
        return await self._settle(
            self._failure(
                "tool_prepare_unexpected_exception",
                ToolErrorCategory.INTERNAL,
                summary,
                repair_owner=RepairOwner.RUNTIME,
                retry_policy=RetryPolicy.NEVER,
                failed_precondition=failed_precondition,
                required_change=(
                    f"Repair the Runtime {stage} failure identified by "
                    f"correlation_id={correlation_id}; do not change or retry the command."
                ),
                correlation_id=correlation_id,
                stage=stage,
            ),
            intent,
            run,
        )
