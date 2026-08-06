"""Deterministic semantic convergence guard for model-requested Tool calls."""

from __future__ import annotations

import hashlib
import json

from fleetops.agents.fleetops.state import ToolAttemptRecord
from fleetops.llm.types import LLMToolCall
from fleetops.tools.core.types import (
    ToolConvergenceGroup,
    ToolEffectKind,
    ToolOutcome,
    ToolProgressKind,
    ToolStatus,
)


MAX_TOOL_ATTEMPTS = 24
SEMANTIC_FAILURE_LIMIT = 3
READ_ONLY_INVESTIGATION_LIMIT = 5


def argument_digest(call: LLMToolCall) -> str:
    try:
        arguments = json.loads(call.arguments_json)
        canonical = json.dumps(
            arguments,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
    except (json.JSONDecodeError, TypeError, ValueError):
        canonical = call.arguments_json
    return _digest(call.name, canonical)


def is_duplicate_failed_call(
    attempts: tuple[ToolAttemptRecord, ...], digest: str
) -> bool:
    return bool(
        attempts
        and attempts[-1].argument_digest == digest
        and attempts[-1].failure_fingerprint is not None
    )


def read_only_investigation_count(
    attempts: tuple[ToolAttemptRecord, ...],
) -> int:
    count = 0
    for attempt in reversed(attempts):
        if attempt.progress_kind is ToolProgressKind.CONTROLLED_EXECUTION:
            break
        if attempt.progress_kind is ToolProgressKind.INVESTIGATION:
            count += 1
    return count


def record_attempt(
    attempts: tuple[ToolAttemptRecord, ...],
    call: LLMToolCall,
    outcome: ToolOutcome,
    digest: str,
    *,
    effect_kind: ToolEffectKind = ToolEffectKind.NONE,
    progress_kind: ToolProgressKind = ToolProgressKind.NONE,
    convergence_group: ToolConvergenceGroup = ToolConvergenceGroup.DEFAULT,
) -> tuple[ToolAttemptRecord, ...]:
    error = outcome.result.error
    issue_codes = tuple(issue.code for issue in error.issues) if error else ()
    fingerprint = _failure_fingerprint(call.name, outcome) if error else None
    record = ToolAttemptRecord(
        call_id=call.id,
        tool_name=call.name,
        effect_kind=effect_kind,
        progress_kind=progress_kind,
        convergence_group=convergence_group,
        argument_digest=digest,
        status=outcome.result.status,
        error_category=error.category if error else None,
        error_code=error.code if error else None,
        issue_codes=issue_codes,
        failure_fingerprint=fingerprint,
    )
    return (attempts + (record,))[-MAX_TOOL_ATTEMPTS:]


def stalled_error_code(attempts: tuple[ToolAttemptRecord, ...]) -> str | None:
    if not attempts or attempts[-1].failure_fingerprint is None:
        return None
    fingerprint = attempts[-1].failure_fingerprint
    consecutive = 0
    for attempt in reversed(attempts):
        if attempt.failure_fingerprint != fingerprint:
            break
        consecutive += 1
    if consecutive >= SEMANTIC_FAILURE_LIMIT:
        return "agent_stalled_on_tool_validation"
    return None


def has_unknown_effect(outcome: ToolOutcome) -> bool:
    return any(
        bool(target.data.get("effect_unknown"))
        for target in outcome.result.target_results
    )


def _failure_fingerprint(tool_name: str, outcome: ToolOutcome) -> str | None:
    error = outcome.result.error
    if error is None or outcome.result.status not in (
        ToolStatus.FAILED,
        ToolStatus.DENIED,
        ToolStatus.CANCELLED,
    ):
        return None
    issue_parts = sorted(
        f"{issue.code}:{'/'.join(str(segment) for segment in issue.path)}"
        for issue in error.issues
    )
    return _digest(
        tool_name,
        error.category.value,
        error.code,
        *issue_parts,
    )


def _digest(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()
