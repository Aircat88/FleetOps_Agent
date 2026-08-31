"""DPAPI-backed write-only storage for model API keys.

Model provider credentials intentionally have their own boundary.  They are
not SSH passwords or private keys, and callers never receive a serializable
credential object.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from fleetops.infrastructure.credentials.windows_secure_store import _protect, _unprotect


@dataclass(frozen=True, slots=True)
class ModelSecretRef:
    ref: str
    version: int


class ModelSecretStore:
    """Stores immutable API-key records encrypted with the current Windows user."""

    def __init__(self, root: Path) -> None:
        if os.name != "nt":
            raise RuntimeError("ModelSecretStore requires Windows DPAPI")
        self._root = Path(root).expanduser().resolve() / "model-credentials"
        self._lock = asyncio.Lock()

    async def put(self, secret: str, *, ref: str | None = None) -> ModelSecretRef:
        if not secret.strip():
            raise ValueError("api_key must not be empty")
        reference = ref or f"model-api-key-{uuid4().hex}"
        async with self._lock:
            return await asyncio.to_thread(self._put_sync, reference, secret)

    async def resolve(self, reference: ModelSecretRef) -> str:
        async with self._lock:
            return await asyncio.to_thread(self._resolve_sync, reference)

    async def remove(self, reference: ModelSecretRef) -> None:
        async with self._lock:
            await asyncio.to_thread(self._remove_sync, reference)

    def _put_sync(self, ref: str, secret: str) -> ModelSecretRef:
        self._root.mkdir(parents=True, exist_ok=True)
        path = self._path(ref)
        if path.exists():
            raise ValueError("model credential references are immutable")
        payload = json.dumps(
            {"ref": ref, "version": 1, "kind": "api_key", "secret": secret},
            ensure_ascii=True,
            separators=(",", ":"),
        ).encode("utf-8")
        temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
        try:
            with temporary.open("xb") as stream:
                stream.write(_protect(payload))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        return ModelSecretRef(ref=ref, version=1)

    def _resolve_sync(self, reference: ModelSecretRef) -> str:
        path = self._path(reference.ref)
        if not path.exists():
            raise KeyError("model credential reference is missing or stale")
        payload = json.loads(_unprotect(path.read_bytes()).decode("utf-8"))
        if (
            payload.get("kind") != "api_key"
            or payload.get("ref") != reference.ref
            or payload.get("version") != reference.version
        ):
            raise KeyError("model credential reference is missing or stale")
        return str(payload["secret"])

    def _remove_sync(self, reference: ModelSecretRef) -> None:
        path = self._path(reference.ref)
        if not path.exists():
            return
        self._resolve_sync(reference)
        path.unlink()

    def _path(self, ref: str) -> Path:
        return self._root / f"{hashlib.sha256(ref.encode('utf-8')).hexdigest()}.dpapi"
