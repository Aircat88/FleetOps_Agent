"""Structured semantic completion proposal and deterministic completion gate."""

from __future__ import annotations

from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from fleetops.agents.fleetops.tool_calls import ToolCallRecord, ToolCallStatus
from fleetops.application.services.interaction_service import (
    InteractionRequest,
    InteractionStatus,
)
from fleetops.application.services.verification_service import (
    VerificationContract,
    VerificationDisposition,
    VerificationFact,
)
from fleetops.application.services.prepared_action_service import PreparedAction


class CompletionOutcome(StrEnum):
    SUCCESS = "success"
    PARTIAL = "partial"
    BLOCKED = "blocked"
    INFORMATIONAL = "informational"


class CompletionProposal(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: CompletionOutcome
    answer: str = Field(min_length=1)
    claimed_action_ids: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    unknown_action_ids: tuple[str, ...] = ()
    unavailable_verification_ids: tuple[str, ...] = ()


class CompletionFacts(Protocol):
    tool_calls: tuple[ToolCallRecord, ...]
    interactions: tuple[InteractionRequest, ...]
    verification_facts: tuple[VerificationFact, ...]


class CompletionBlocked(ValueError):
    def __init__(self, reasons: tuple[str, ...]) -> None:
        self.reasons = reasons
        super().__init__(", ".join(reasons))


class CompletionGate:
    def __call__(
        self,
        proposal: CompletionProposal,
        *,
        tool_calls: tuple[ToolCallRecord, ...] = (),
        interactions: tuple[InteractionRequest, ...] = (),
        verification_facts: tuple[VerificationFact, ...] = (),
        required_contracts: tuple[VerificationContract, ...] = (),
        prepared_actions: tuple[PreparedAction, ...] = (),
    ) -> CompletionProposal:
        reasons: list[str] = []
        unresolved = {
            ToolCallStatus.PROPOSED,
            ToolCallStatus.PREPARING,
            ToolCallStatus.AWAITING_INTERACTION,
            ToolCallStatus.RUNNING,
        }
        if any(call.status in unresolved for call in tool_calls):
            reasons.append("unresolved_tool_calls")
        unknown_ids = {
            call.prepared_action_id
            for call in tool_calls
            if call.status is ToolCallStatus.UNKNOWN and call.prepared_action_id
        }
        if proposal.outcome is CompletionOutcome.SUCCESS and unknown_ids:
            reasons.append("unknown_effects")
        if proposal.outcome in {CompletionOutcome.PARTIAL, CompletionOutcome.BLOCKED}:
            if unknown_ids - set(proposal.unknown_action_ids):
                reasons.append("undisclosed_unknown_effects")
        if any(item.status is InteractionStatus.PENDING for item in interactions):
            reasons.append("pending_interaction")
        failed = {
            item.contract_id
            for item in verification_facts
            if item.disposition is VerificationDisposition.FAILED
        }
        if proposal.outcome is CompletionOutcome.SUCCESS and failed:
            reasons.append("failed_verification")
        observed_contracts = {item.contract_id for item in verification_facts}
        missing_required = {
            item.contract_id for item in required_contracts
            if item.required and item.contract_id not in observed_contracts
        }
        unavailable_blocking = {
            item.contract_id for item in required_contracts
            if item.unavailable_policy == "block"
            and any(
                fact.contract_id == item.contract_id
                and fact.disposition is VerificationDisposition.UNAVAILABLE
                for fact in verification_facts
            )
        }
        if proposal.outcome is CompletionOutcome.SUCCESS and missing_required:
            reasons.append("missing_required_verification")
        if proposal.outcome is CompletionOutcome.SUCCESS and unavailable_blocking:
            reasons.append("unavailable_required_verification")
        if proposal.outcome is CompletionOutcome.INFORMATIONAL and proposal.claimed_action_ids:
            reasons.append("informational_claims_actions")
        action_ids = {item.action_id for item in prepared_actions}
        if set(proposal.claimed_action_ids) - action_ids:
            reasons.append("unknown_claimed_actions")
        completed_action_ids = {
            call.prepared_action_id for call in tool_calls
            if call.prepared_action_id
            and call.status in {ToolCallStatus.SUCCEEDED, ToolCallStatus.PARTIAL}
        }
        if proposal.outcome is CompletionOutcome.SUCCESS and (
            set(proposal.claimed_action_ids) != completed_action_ids
        ):
            reasons.append("incomplete_action_claims")
        known_evidence = {
            reference for call in tool_calls for reference in call.artifact_ids
        } | {
            reference for fact in verification_facts for reference in fact.evidence_refs
        }
        if set(proposal.evidence_refs) - known_evidence:
            reasons.append("unknown_evidence_refs")
        unavailable = {
            item.contract_id for item in verification_facts
            if item.disposition is VerificationDisposition.UNAVAILABLE
        }
        if proposal.outcome in {CompletionOutcome.PARTIAL, CompletionOutcome.BLOCKED}:
            if unavailable - set(proposal.unavailable_verification_ids):
                reasons.append("undisclosed_unavailable_verification")
        if reasons:
            raise CompletionBlocked(tuple(reasons))
        return proposal
