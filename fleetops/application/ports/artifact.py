"""Artifact storage contracts for complete, sanitized outputs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Protocol


class RedactionClass(StrEnum):
    PUBLIC = "public"
    SANITIZED = "sanitized"
    SENSITIVE = "sensitive"


@dataclass(frozen=True, slots=True)
class ArtifactMetadata:
    artifact_id: str
    session_id: str
    run_id: str | None
    tool_call_part_id: str | None
    media_type: str
    byte_count: int
    line_count: int | None
    sha256: str
    storage_key: str
    redaction_class: RedactionClass
    created_at: datetime


class ArtifactStore(Protocol):
    async def write(
        self,
        content: bytes,
        *,
        session_id: str,
        run_id: str | None,
        tool_call_part_id: str | None,
        media_type: str,
        redaction_class: RedactionClass = RedactionClass.SANITIZED,
    ) -> ArtifactMetadata: ...

    async def read(self, artifact_id: str) -> bytes: ...
    async def metadata(self, artifact_id: str) -> ArtifactMetadata | None: ...
    async def list_session(self, session_id: str) -> tuple[ArtifactMetadata, ...]: ...
    async def export_session(self, session_id: str, destination: Path) -> Path: ...
    async def delete_session(self, session_id: str) -> tuple[str, ...]: ...


class ArtifactMetadataIndex(Protocol):
    async def record_artifact(self, metadata: ArtifactMetadata) -> None: ...
    async def list_artifacts(
        self, session_id: str
    ) -> tuple[ArtifactMetadata, ...]: ...
