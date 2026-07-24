"""Deterministic in-memory implementations of mandatory ports."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from fleetops.agent_runtime.events import JSONValue
from fleetops.agent_runtime.run_context import RunContext
from fleetops.agent_runtime.tools.types import TargetResult, ToolDefinition
from fleetops.application.ports.audit import (
    AuditRecord,
    RunAuditRecord,
    SessionLifecycleAuditRecord,
    SessionRunAuditRecord,
)
from fleetops.application.ports.evidence import (
    EvidenceMetadata,
    EvidenceRef,
)
from fleetops.application.ports.policy import (
    PolicyDecision,
    PolicyDisposition,
)
from fleetops.application.ports.target_resolver import TargetResolutionError


class MemoryAuditPort:
    def __init__(self, *, fail_on_event: str | None = None) -> None:
        self.records: list[
            AuditRecord
            | RunAuditRecord
            | SessionRunAuditRecord
            | SessionLifecycleAuditRecord
        ] = []
        self.fail_on_event = fail_on_event

    async def append(
        self,
        record: AuditRecord
        | RunAuditRecord
        | SessionRunAuditRecord
        | SessionLifecycleAuditRecord,
    ) -> None:
        event = record.event.value if hasattr(record.event, "value") else record.event
        if self.fail_on_event == event:
            raise OSError("scripted audit failure")
        self.records.append(record)


class MemoryEvidencePort:
    def __init__(self, *, fail: bool = False) -> None:
        self.entries: list[dict[str, Any]] = []
        self.fail = fail

    async def save_tool_output(
        self,
        run_id: str,
        tool_name: str,
        target_ids: tuple[str, ...],
        sanitized_data: JSONValue,
        sanitized_raw_output: str | None,
        sanitized_target_results: tuple[TargetResult, ...],
        metadata: EvidenceMetadata,
    ) -> EvidenceRef:
        if self.fail:
            raise OSError("scripted evidence failure")
        reference = EvidenceRef(f"ev-{len(self.entries) + 1}")
        self.entries.append(
            {
                "ref": reference,
                "run_id": run_id,
                "tool_name": tool_name,
                "target_ids": target_ids,
                "data": sanitized_data,
                "raw_output": sanitized_raw_output,
                "target_results": sanitized_target_results,
                "metadata": metadata,
            }
        )
        return reference


@dataclass(frozen=True, slots=True)
class StaticPolicy:
    decision: PolicyDecision = PolicyDecision(
        disposition=PolicyDisposition.ALLOW,
        reason_code="allowed",
        safe_reason="Allowed by test policy",
    )
    version: str = "test-policy-v1"

    async def evaluate(
        self,
        actor_id: str,
        environment_id: str,
        definition: ToolDefinition,
        target_ids: tuple[str, ...],
        validated_input: BaseModel,
    ) -> PolicyDecision:
        del actor_id, environment_id, definition, target_ids, validated_input
        return self.decision


class StaticTargetResolver:
    def __init__(self, allowed_targets: set[str] | frozenset[str]) -> None:
        self.allowed_targets = frozenset(allowed_targets)

    async def resolve(
        self,
        definition: ToolDefinition,
        validated_input: BaseModel,
        run: RunContext,
    ) -> tuple[str, ...]:
        del definition, run
        value = getattr(validated_input, "target_id", None)
        if not isinstance(value, str) or value not in self.allowed_targets:
            raise TargetResolutionError("Target is not registered or authorized")
        return (value,)


class FakeRedactor:
    def __init__(self, secrets: tuple[str, ...] = ()) -> None:
        self._secrets = tuple(item for item in secrets if item)

    def redact(self, text: str) -> str:
        result = text
        for secret in self._secrets:
            result = result.replace(secret, "[REDACTED]")
        return result
