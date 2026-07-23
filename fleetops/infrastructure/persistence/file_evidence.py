"""Immutable content-addressed Canonical Evidence files."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
from uuid import uuid4

from fleetops.agent_runtime.events import JSONValue
from fleetops.agent_runtime.tools.types import TargetResult
from fleetops.application.ports.evidence import EvidenceMetadata, EvidenceRef


_IDENTIFIER = re.compile(r"^[a-zA-Z0-9_-]{1,128}$")
_PREFIX = "evidence://"


class FileEvidencePort:
    def __init__(self, root: Path) -> None:
        self._root = root.resolve()
        self._write_lock = asyncio.Lock()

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
        if not _IDENTIFIER.fullmatch(run_id):
            raise ValueError("invalid evidence run ID")
        payload = {
            "schema_version": 1,
            "run_id": run_id,
            "tool_name": tool_name,
            "target_ids": list(target_ids),
            "data": sanitized_data,
            "raw_output": sanitized_raw_output,
            "target_results": [_target_result(item) for item in sanitized_target_results],
            "metadata": metadata.model_dump(mode="json"),
        }
        canonical = _canonical_bytes(payload)
        digest = hashlib.sha256(canonical).hexdigest()
        envelope = dict(payload, content_hash=digest)
        async with self._write_lock:
            await asyncio.to_thread(self._write, run_id, digest, envelope)
        return EvidenceRef(f"{_PREFIX}{run_id}/{digest}")

    async def load(self, reference: EvidenceRef) -> dict[str, object]:
        run_id, digest = _parse_reference(str(reference))
        return await asyncio.to_thread(self._load, run_id, digest)

    def _write(self, run_id: str, digest: str, envelope: dict[str, object]) -> None:
        directory = (self._root / run_id).resolve()
        if self._root not in directory.parents:
            raise ValueError("evidence path escaped root")
        directory.mkdir(parents=True, exist_ok=True)
        destination = directory / f"{digest}.json"
        if destination.exists():
            return
        temporary = directory / f".{digest}.{uuid4().hex}.tmp"
        content = json.dumps(
            envelope, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        try:
            with temporary.open("xb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
        finally:
            if temporary.exists():
                temporary.unlink()

    def _load(self, run_id: str, digest: str) -> dict[str, object]:
        path = (self._root / run_id / f"{digest}.json").resolve()
        if self._root not in path.parents:
            raise ValueError("evidence path escaped root")
        envelope = json.loads(path.read_text(encoding="utf-8"))
        stored_hash = envelope.pop("content_hash", None)
        actual_hash = hashlib.sha256(_canonical_bytes(envelope)).hexdigest()
        if stored_hash != digest or actual_hash != digest:
            raise ValueError("canonical evidence hash mismatch")
        envelope["content_hash"] = stored_hash
        return envelope


def _parse_reference(reference: str) -> tuple[str, str]:
    if not reference.startswith(_PREFIX):
        raise ValueError("invalid evidence reference")
    parts = reference[len(_PREFIX) :].split("/")
    if len(parts) != 2 or not _IDENTIFIER.fullmatch(parts[0]):
        raise ValueError("invalid evidence reference")
    if not re.fullmatch(r"[0-9a-f]{64}", parts[1]):
        raise ValueError("invalid evidence digest")
    return parts[0], parts[1]


def _canonical_bytes(payload: object) -> bytes:
    return json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def _target_result(item: TargetResult) -> dict[str, object]:
    error = item.error
    return {
        "target_id": item.target_id,
        "status": item.status.value,
        "data": dict(item.data),
        "error": (
            {
                "code": error.code,
                "category": error.category.value,
                "safe_message": error.safe_message,
                "retryable": error.retryable,
            }
            if error is not None
            else None
        ),
    }
