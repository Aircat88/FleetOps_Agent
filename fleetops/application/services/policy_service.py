"""Evaluate normalized permission requests against FleetOps policy rules."""

from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING

from fleetops.application.ports.local_execution import (
    AnalysisCompleteness,
    LocalEffect,
    LocalExecutionAction,
)
from fleetops.application.ports.policy import (
    CapabilityClause,
    CapabilityProtocol,
    EffectClass,
    PermissionRequest,
    PlanStage,
    PolicyDecision,
    PolicyDisposition,
)
from fleetops.application.services.workspace_guard import (
    evaluate_normalized_local_permission,
)

if TYPE_CHECKING:
    from fleetops.application.services.deny_patterns import DenyPatternMatcher


class FleetOpsPolicy:
    def __init__(
        self,
        environment_id: str,
        *,
        version: str = "fleetops-command-policy-v4",
        allowed_actor_ids: frozenset[str] | None = None,
        rules: tuple[CommandPolicyRule, ...] = (),
        deny_matcher: DenyPatternMatcher | None = None,
        local_deny_matcher: DenyPatternMatcher | None = None,
    ) -> None:
        self._environment_id = environment_id
        self.version = version
        self._allowed_actor_ids = allowed_actor_ids
        self._rules = rules
        self._deny_matcher = deny_matcher
        self._local_deny_matcher = local_deny_matcher

    async def evaluate(self, request: PermissionRequest) -> PolicyDecision:
        if request.environment_id != self._environment_id:
            return self._deny("environment_denied", "Environment is not allowed")
        if self._allowed_actor_ids is not None and request.actor_id not in self._allowed_actor_ids:
            return self._deny("actor_denied", "Actor is not allowed")
        if request.protocol is CapabilityProtocol.REMOTE_SHELL:
            return PolicyDecision(
                PolicyDisposition.REQUIRE_APPROVAL,
                "remote_execute_approval_required",
                "Every remote command requires an explicit one-time approval.",
                grantable=False,
            )
        if (
            request.protocol is not CapabilityProtocol.LOCAL_SHELL
            and any(clause.effect_class is EffectClass.UNKNOWN for clause in request.clauses)
        ):
            return self._deny("unknown_effect", "Command effect could not be determined")
        if self._deny_matcher is not None and request.protocol in {
            CapabilityProtocol.CONTROLLED_SHELL,
            CapabilityProtocol.SHELL_ARGV,
        }:
            for clause in request.clauses:
                denied = self._deny_matcher.check(clause.normalized_pattern)
                if denied is not None:
                    return self._deny(
                        "dangerous_command_blocked",
                        f"Dangerous command blocked: {denied[1]}",
                        clause,
                    )
        if request.protocol is CapabilityProtocol.LOCAL_SHELL:
            return self._evaluate_local(request)

        write_clauses = tuple(
            clause for clause in request.clauses
            if clause.effect_class is EffectClass.WRITE
        )
        if not write_clauses:
            if request.protocol is CapabilityProtocol.CONTROLLED_SHELL:
                return self._deny(
                    "write_command_not_allowed",
                    "Controlled Shell requires at least one write clause",
                )
            return PolicyDecision(
                PolicyDisposition.ALLOW,
                "governed_read",
                "Normalized read-only capability is allowed",
            )

        if request.protocol is CapabilityProtocol.CONTROLLED_SHELL and any(
            clause.stage is not PlanStage.VERIFICATION
            for clause in request.clauses
            if clause.effect_class is EffectClass.READ
        ):
            return self._deny(
                "verification_command_not_allowed",
                "Controlled-plan reads must be frozen verification steps",
            )

        candidates = tuple(rule for rule in self._rules if rule.matches_envelope(request))
        if not candidates:
            same_capability = tuple(
                rule for rule in self._rules if rule.matches_capability(request)
            )
            if not same_capability:
                return self._deny("write_disabled", "Write capabilities are disabled")
            same_service = tuple(
                rule for rule in same_capability if rule.matches_service(request)
            )
            if not same_service:
                return self._deny(
                    "service_target_mismatch",
                    "Controlled Shell service does not match an allowed capability",
                )
            return self._deny("target_not_allowed", "Target set is not allowed")

        matched_ids = []
        grantable = True
        for clause in write_clauses:
            matches = tuple(rule for rule in candidates if rule.matches_clause(clause))
            denied = self._select(matches, PolicyDisposition.DENY)
            if denied is not None:
                return PolicyDecision(
                    PolicyDisposition.DENY,
                    denied.rule_id,
                    denied.safe_reason,
                    (denied.rule_id,),
                    clause.stage,
                    clause.batch_id,
                    clause.step_id,
                    clause.target_id,
                )
            approval = self._select(matches, PolicyDisposition.REQUIRE_APPROVAL)
            if approval is None:
                return self._deny_clause(clause, candidates)
            matched_ids.append(approval.rule_id)
            grantable = grantable and approval.grantable
        return PolicyDecision(
            PolicyDisposition.REQUIRE_APPROVAL,
            "effect_requires_approval",
            "Exact prepared action requires approval",
            tuple(dict.fromkeys(matched_ids)),
            grantable=grantable,
        )

    def _evaluate_local(self, request: PermissionRequest) -> PolicyDecision:
        execution = request.local_execution
        if execution is None:
            return self._deny(
                "local_execution_not_normalized",
                "Local execution did not cross the normalization boundary",
            )
        if execution.action is LocalExecutionAction.OBSERVE:
            return PolicyDecision(
                PolicyDisposition.ALLOW,
                "owned_process_observation",
                "Observation of a session-owned process is allowed",
            )
        if execution.action is LocalExecutionAction.KILL:
            return PolicyDecision(
                PolicyDisposition.ALLOW,
                "owned_process_termination",
                "Termination of a session-owned process is allowed",
            )
        if self._local_deny_matcher is not None:
            denied = self._local_deny_matcher.check(execution.original_command)
            if denied is not None:
                return self._deny(
                    "dangerous_command_blocked",
                    f"Dangerous command blocked: {denied[1]}",
                )
        if not request.workspace_root or not execution.canonical_cwd:
            return self._deny(
                "workspace_required", "Local command execution requires a workspace"
            )
        disposition = evaluate_normalized_local_permission(execution, request.workspace_root)
        if disposition == "require_approval":
            return PolicyDecision(
                PolicyDisposition.REQUIRE_APPROVAL,
                "workspace_boundary_requires_approval",
                "Local command may write outside the workspace",
                ("workspace_boundary",),
            )
        if execution.analysis.completeness is AnalysisCompleteness.INCOMPLETE:
            return PolicyDecision(
                PolicyDisposition.REQUIRE_APPROVAL,
                "local_analysis_incomplete",
                "Local command could not be analyzed completely",
                tuple(
                    f"local_analysis:{item}"
                    for item in execution.analysis.reason_codes
                ) or ("local_analysis:unknown",),
            )
        allowed_effects = {
            LocalEffect.WORKSPACE_READ,
            LocalEffect.WORKSPACE_WRITE,
            LocalEffect.DEPENDENCY_CHANGE,
        }
        disallowed = execution.analysis.effects - allowed_effects
        if disallowed:
            names = tuple(sorted(item.value for item in disallowed))
            return PolicyDecision(
                PolicyDisposition.REQUIRE_APPROVAL,
                "local_effects_require_approval",
                "Local command has an environment-level effect",
                tuple(f"local_effect:{item}" for item in names),
            )
        return PolicyDecision(
            PolicyDisposition.ALLOW,
            "local_workspace_effects_allowed",
            "Local command has a recognized workspace-confined effect",
        )

    @staticmethod
    def _select(
        rules: tuple[CommandPolicyRule, ...], disposition: PolicyDisposition
    ) -> CommandPolicyRule | None:
        selected = tuple(rule for rule in rules if rule.disposition is disposition)
        if not selected:
            return None
        return sorted(selected, key=lambda item: (-item.priority, item.rule_id))[0]

    @classmethod
    def _deny_clause(
        cls,
        clause: CapabilityClause,
        candidates: tuple[CommandPolicyRule, ...],
    ) -> PolicyDecision:
        if not any(rule.matches_target(clause) for rule in candidates):
            return cls._deny("target_not_allowed", "Target is not allowed", clause)
        target_rules = tuple(rule for rule in candidates if rule.matches_target(clause))
        if not any(rule.matches_timeout(clause) for rule in target_rules):
            return cls._deny(
                "timeout_exceeded", "Step timeout exceeds the allowed limit", clause
            )
        timeout_rules = tuple(rule for rule in target_rules if rule.matches_timeout(clause))
        if not any(rule.matches_paths(clause) for rule in timeout_rules):
            return cls._deny("path_not_allowed", "Step path scope is not allowed", clause)
        return cls._deny(
            "write_command_not_allowed", "Write command is not allowed", clause
        )

    @staticmethod
    def _deny(
        code: str,
        reason: str,
        clause: CapabilityClause | None = None,
    ) -> PolicyDecision:
        return PolicyDecision(
            PolicyDisposition.DENY,
            code,
            reason,
            stage=clause.stage if clause else None,
            batch_id=clause.batch_id if clause else None,
            step_id=clause.step_id if clause else None,
            target_id=clause.target_id if clause else None,
        )


@dataclass(frozen=True, slots=True)
class CommandPolicyRule:
    """Declarative normalized-command rule; DENY wins across matches."""

    rule_id: str
    disposition: PolicyDisposition
    safe_reason: str
    environments: frozenset[str] = frozenset()
    actor_ids: frozenset[str] = frozenset()
    tool_names: frozenset[str] = frozenset()
    protocols: frozenset[CapabilityProtocol] = frozenset()
    target_ids: frozenset[str] = frozenset()
    service_ids: frozenset[str] = frozenset()
    path_prefixes: tuple[str, ...] = ()
    command_patterns: tuple[str, ...] = ()
    effects: frozenset[EffectClass] = frozenset()
    max_target_count: int | None = None
    max_timeout_seconds: float | None = None
    priority: int = 0
    grantable: bool = False

    def __post_init__(self) -> None:
        if not self.rule_id or not self.safe_reason:
            raise ValueError("policy rule identity and reason must not be blank")
        if self.max_target_count is not None and self.max_target_count <= 0:
            raise ValueError("policy rule max target count must be positive")
        if self.max_timeout_seconds is not None and self.max_timeout_seconds <= 0:
            raise ValueError("policy rule max timeout must be positive")

    def matches_capability(self, request: PermissionRequest) -> bool:
        if self.environments and request.environment_id not in self.environments:
            return False
        if self.actor_ids and request.actor_id not in self.actor_ids:
            return False
        if self.tool_names and request.tool_name not in self.tool_names:
            return False
        if self.protocols and request.protocol not in self.protocols:
            return False
        return True

    def matches_envelope(self, request: PermissionRequest) -> bool:
        return (
            self.matches_capability(request)
            and self.matches_service(request)
            and self.matches_target_count(request)
        )

    def matches_service(self, request: PermissionRequest) -> bool:
        if self.service_ids and not set(request.service_ids) <= self.service_ids:
            return False
        return not self.service_ids or bool(request.service_ids)

    def matches_target_count(self, request: PermissionRequest) -> bool:
        return (
            self.max_target_count is None
            or request.target_count <= self.max_target_count
        )

    def matches_target(self, clause: CapabilityClause) -> bool:
        return not self.target_ids or clause.target_id in self.target_ids

    def matches_timeout(self, clause: CapabilityClause) -> bool:
        return (
            self.max_timeout_seconds is None
            or clause.timeout_seconds <= self.max_timeout_seconds
        )

    def matches_paths(self, clause: CapabilityClause) -> bool:
        if not self.path_prefixes:
            return True
        return all(
            any(
                path == prefix or path.startswith(prefix.rstrip("/") + "/")
                for prefix in self.path_prefixes
            )
            for path in clause.path_scope
        )

    def matches_clause(self, clause: CapabilityClause) -> bool:
        if self.effects and clause.effect_class not in self.effects:
            return False
        if not self.matches_target(clause) or not self.matches_timeout(clause):
            return False
        if not self.matches_paths(clause):
            return False
        return not self.command_patterns or any(
            fnmatchcase(clause.normalized_pattern, rule_pattern)
            for rule_pattern in self.command_patterns
        )
