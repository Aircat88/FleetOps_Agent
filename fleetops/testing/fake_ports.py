"""Deterministic in-memory implementations of mandatory ports."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any

from fleetops.application.ports.audit import (
    AuditRecord,
    ControlledExecutionAuditRecord,
    LocalProcessAuditRecord,
    KnowledgeAuditRecord,
    PluginLifecycleAuditRecord,
    RunAuditRecord,
    SessionLifecycleAuditRecord,
    SessionRunAuditRecord,
)
from fleetops.application.ports.artifact import ArtifactMetadata, RedactionClass
from fleetops.application.ports.policy import (
    PolicyDecision,
    PolicyDisposition,
)
from fleetops.application.ports.target_resolver import (
    TargetResolutionError,
    TargetResolutionRequest,
)


class MemoryAuditPort:
    def __init__(self, *, fail_on_event: str | None = None) -> None:
        self.records: list[
            AuditRecord
            | RunAuditRecord
            | SessionRunAuditRecord
            | SessionLifecycleAuditRecord
            | ControlledExecutionAuditRecord
            | LocalProcessAuditRecord
            | PluginLifecycleAuditRecord
            | KnowledgeAuditRecord
        ] = []
        self.fail_on_event = fail_on_event

    async def append(
        self,
        record: AuditRecord
        | RunAuditRecord
        | SessionRunAuditRecord
        | SessionLifecycleAuditRecord
        | ControlledExecutionAuditRecord
        | LocalProcessAuditRecord
        | PluginLifecycleAuditRecord
        | KnowledgeAuditRecord,
    ) -> None:
        event = record.event.value if hasattr(record.event, "value") else record.event
        if self.fail_on_event == event:
            raise OSError("scripted audit failure")
        self.records.append(record)


class MemoryArtifactStore:
    def __init__(self, *, fail: bool = False) -> None:
        self.entries: list[dict[str, Any]] = []
        self.fail = fail

    async def write(
        self,
        content: bytes,
        *,
        session_id: str,
        run_id: str | None,
        tool_call_part_id: str | None,
        media_type: str,
        redaction_class: RedactionClass = RedactionClass.SANITIZED,
    ) -> ArtifactMetadata:
        if self.fail:
            raise OSError("scripted Artifact failure")
        digest = hashlib.sha256(content).hexdigest()
        artifact_id = f"{len(self.entries) + 1:064x}"
        metadata = ArtifactMetadata(
            artifact_id, session_id, run_id, tool_call_part_id, media_type,
            len(content), content.count(b"\n") + (1 if content else 0), digest,
            artifact_id, redaction_class, datetime.now(timezone.utc),
        )
        try:
            payload = json.loads(content)
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = {"content": content}
        payload.update({"ref": f"artifact://{artifact_id}", "metadata": metadata, "content": content})
        self.entries.append(payload)
        return metadata

    async def read(self, artifact_id: str) -> bytes:
        for entry in self.entries:
            if entry["metadata"].artifact_id == artifact_id:
                return entry["content"]
        raise FileNotFoundError(artifact_id)

    async def metadata(self, artifact_id: str) -> ArtifactMetadata | None:
        for entry in self.entries:
            if entry["metadata"].artifact_id == artifact_id:
                return entry["metadata"]
        return None

    async def list_session(self, session_id: str) -> tuple[ArtifactMetadata, ...]:
        return tuple(entry["metadata"] for entry in self.entries if entry["metadata"].session_id == session_id)

    async def export_session(self, session_id: str, destination: Path) -> Path:
        raise NotImplementedError

    async def delete_session(self, session_id: str) -> tuple[str, ...]:
        removed = tuple(entry["metadata"].artifact_id for entry in self.entries if entry["metadata"].session_id == session_id)
        self.entries[:] = [entry for entry in self.entries if entry["metadata"].session_id != session_id]
        return removed


@dataclass(frozen=True, slots=True)
class StaticPolicy:
    decision: PolicyDecision = PolicyDecision(
        disposition=PolicyDisposition.ALLOW,
        reason_code="allowed",
        safe_reason="Allowed by test policy",
    )
    version: str = "test-policy-v1"

    async def evaluate(self, request) -> PolicyDecision:
        del request
        return self.decision


class StaticTargetResolver:
    def __init__(self, allowed_targets: set[str] | frozenset[str]) -> None:
        self.allowed_targets = frozenset(allowed_targets)

    async def resolve(
        self,
        request: TargetResolutionRequest,
    ) -> tuple[str, ...]:
        value = getattr(request.validated_input, "target_id", None)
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
