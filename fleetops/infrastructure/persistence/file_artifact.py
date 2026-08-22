"""Atomic content-addressed Artifact storage outside project workspaces."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
from uuid import uuid4

from fleetops.application.ports.artifact import (
    ArtifactMetadata,
    ArtifactMetadataIndex,
    RedactionClass,
)


_ID = re.compile(r"^[a-zA-Z0-9_-]{1,128}$")


class FileArtifactStore:
    def __init__(
        self, root: Path, *, metadata_index: ArtifactMetadataIndex | None = None
    ) -> None:
        self.root = root.expanduser().resolve()
        self._lock = asyncio.Lock()
        self._metadata_index = metadata_index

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
        _validate_id(session_id, "session_id")
        if run_id is not None:
            _validate_id(run_id, "run_id")
        digest = hashlib.sha256(content).hexdigest()
        artifact_id = hashlib.sha256(
            f"{session_id}\0{run_id or ''}\0{tool_call_part_id or ''}\0"
            f"{digest}\0{media_type}".encode("utf-8")
        ).hexdigest()
        created_at = datetime.now(timezone.utc)
        storage_key = f"{session_id}/{digest[:2]}/{digest}.bin"
        line_count = content.count(b"\n") + (1 if content else 0)
        metadata = ArtifactMetadata(
            artifact_id=artifact_id,
            session_id=session_id,
            run_id=run_id,
            tool_call_part_id=tool_call_part_id,
            media_type=media_type,
            byte_count=len(content),
            line_count=(line_count if media_type.startswith("text/") else None),
            sha256=digest,
            storage_key=storage_key,
            redaction_class=redaction_class,
            created_at=created_at,
        )
        async with self._lock:
            await asyncio.to_thread(self._write_sync, metadata, content)
            if self._metadata_index is not None:
                await self._metadata_index.record_artifact(metadata)
        return metadata

    async def read(self, artifact_id: str) -> bytes:
        metadata = await self.metadata(artifact_id)
        if metadata is None:
            raise FileNotFoundError(artifact_id)
        path = self._resolve_key(metadata.storage_key)
        content = await asyncio.to_thread(path.read_bytes)
        if hashlib.sha256(content).hexdigest() != metadata.sha256:
            raise ValueError("Artifact content hash mismatch")
        return content

    async def metadata(self, artifact_id: str) -> ArtifactMetadata | None:
        if not re.fullmatch(r"[0-9a-f]{64}", artifact_id):
            raise ValueError("invalid artifact_id")
        path = self.root / "metadata" / f"{artifact_id}.json"
        if not path.exists():
            return None
        payload = await asyncio.to_thread(path.read_text, encoding="utf-8")
        return _metadata_from_json(json.loads(payload))

    async def list_session(self, session_id: str) -> tuple[ArtifactMetadata, ...]:
        _validate_id(session_id, "session_id")
        metadata_root = self.root / "metadata"
        if not metadata_root.exists():
            return ()
        paths = tuple(metadata_root.glob("*.json"))
        values = []
        for path in paths:
            payload = await asyncio.to_thread(path.read_text, encoding="utf-8")
            item = _metadata_from_json(json.loads(payload))
            if item.session_id == session_id:
                values.append(item)
        return tuple(sorted(values, key=lambda item: (item.created_at, item.artifact_id)))

    async def export_session(self, session_id: str, destination: Path) -> Path:
        destination = destination.expanduser().resolve()
        destination.mkdir(parents=True, exist_ok=True)
        manifest = []
        for item in await self.list_session(session_id):
            content = await self.read(item.artifact_id)
            target = destination / f"{item.artifact_id}.bin"
            await asyncio.to_thread(target.write_bytes, content)
            manifest.append(_metadata_to_json(item))
        manifest_path = destination / "manifest.json"
        await asyncio.to_thread(
            manifest_path.write_text,
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return manifest_path

    async def delete_session(self, session_id: str) -> tuple[str, ...]:
        async with self._lock:
            return await asyncio.to_thread(self._delete_session_sync, session_id)

    def _write_sync(self, metadata: ArtifactMetadata, content: bytes) -> None:
        destination = self._resolve_key(metadata.storage_key)
        destination.parent.mkdir(parents=True, exist_ok=True)
        self._atomic_write(destination, content)
        metadata_path = self.root / "metadata" / f"{metadata.artifact_id}.json"
        metadata_path.parent.mkdir(parents=True, exist_ok=True)
        self._atomic_write(
            metadata_path,
            json.dumps(
                _metadata_to_json(metadata),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8"),
        )

    def _delete_session_sync(self, session_id: str) -> tuple[str, ...]:
        _validate_id(session_id, "session_id")
        removed = []
        metadata_root = self.root / "metadata"
        for path in metadata_root.glob("*.json") if metadata_root.exists() else ():
            item = _metadata_from_json(json.loads(path.read_text(encoding="utf-8")))
            if item.session_id != session_id:
                continue
            content_path = self._resolve_key(item.storage_key)
            content_path.unlink(missing_ok=True)
            path.unlink(missing_ok=True)
            removed.append(item.artifact_id)
        session_root = (self.root / session_id).resolve()
        if self.root in session_root.parents and session_root.exists():
            shutil.rmtree(session_root)
        return tuple(sorted(removed))

    def _resolve_key(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if self.root not in path.parents:
            raise ValueError("Artifact storage key escaped root")
        return path

    @staticmethod
    def _atomic_write(destination: Path, content: bytes) -> None:
        AtomicContentWriter.write_bytes(destination, content)


class AtomicContentWriter:
    """Shared fsync + replace primitive for artifacts and attachments."""

    @staticmethod
    def write_bytes(destination: Path, content: bytes) -> None:
        AtomicContentWriter.write_chunks(destination, (content,))

    @staticmethod
    def write_chunks(destination: Path, chunks) -> None:
        if destination.exists():
            return
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(f".{destination.name}.{uuid4().hex}.tmp")
        try:
            with temporary.open("xb") as stream:
                for chunk in chunks:
                    if chunk:
                        stream.write(chunk)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)


def _validate_id(value: str, name: str) -> None:
    if not _ID.fullmatch(value):
        raise ValueError(f"invalid {name}")


def _metadata_to_json(value: ArtifactMetadata) -> dict[str, object]:
    payload = asdict(value)
    payload["redaction_class"] = value.redaction_class.value
    payload["created_at"] = value.created_at.isoformat()
    return payload


def _metadata_from_json(payload: dict[str, object]) -> ArtifactMetadata:
    return ArtifactMetadata(
        artifact_id=str(payload["artifact_id"]),
        session_id=str(payload["session_id"]),
        run_id=(str(payload["run_id"]) if payload.get("run_id") is not None else None),
        tool_call_part_id=(
            str(payload["tool_call_part_id"])
            if payload.get("tool_call_part_id") is not None
            else None
        ),
        media_type=str(payload["media_type"]), byte_count=int(payload["byte_count"]),
        line_count=(int(payload["line_count"]) if payload.get("line_count") is not None else None),
        sha256=str(payload["sha256"]), storage_key=str(payload["storage_key"]),
        redaction_class=RedactionClass(str(payload["redaction_class"])),
        created_at=datetime.fromisoformat(str(payload["created_at"])),
    )
