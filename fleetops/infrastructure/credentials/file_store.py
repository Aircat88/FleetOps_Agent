"""Single-user file credential store located in the application data directory."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from uuid import uuid4

from fleetops.application.ports.credential_store import (
    CredentialKind,
    ResolvedCredential,
)
from fleetops.domain.machine import CredentialRef


class FileCredentialStore:
    def __init__(self, path: Path) -> None:
        self.path = path.expanduser().resolve()
        self._lock = asyncio.Lock()

    async def resolve(self, reference: CredentialRef) -> ResolvedCredential:
        async with self._lock:
            payload = await asyncio.to_thread(self._load)
        record = payload.get("credentials", {}).get(reference.ref)
        if not isinstance(record, dict) or record.get("version") != reference.version:
            raise KeyError("credential reference is missing or stale")
        return ResolvedCredential(
            CredentialKind(record["kind"]),
            str(record["secret"]),
            str(record["passphrase"]) if record.get("passphrase") else None,
        )

    async def put(
        self, ref: str, kind: CredentialKind, secret: str, *, passphrase: str | None = None
    ) -> CredentialRef:
        if not ref.strip() or not secret:
            raise ValueError("credential reference and secret must not be blank")
        async with self._lock:
            return await asyncio.to_thread(self._put_sync, ref, kind, secret, passphrase)

    def _put_sync(
        self, ref: str, kind: CredentialKind, secret: str, passphrase: str | None
    ) -> CredentialRef:
        payload = self._load()
        credentials = payload.setdefault("credentials", {})
        current = credentials.get(ref)
        version = int(current.get("version", 0)) + 1 if isinstance(current, dict) else 1
        credentials[ref] = {
            "version": version, "kind": kind.value, "secret": secret,
            "passphrase": passphrase,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f".{self.path.name}.{uuid4().hex}.tmp")
        try:
            with temporary.open("x", encoding="utf-8", newline="\n") as stream:
                json.dump(payload, stream, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.chmod(temporary, 0o600)
            except OSError:
                pass
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)
        return CredentialRef(ref=ref, version=version)

    def _load(self) -> dict[str, object]:
        if not self.path.exists():
            return {"schema_version": 1, "credentials": {}}
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        if payload.get("schema_version") != 1 or not isinstance(payload.get("credentials"), dict):
            raise ValueError("unsupported credential store schema")
        return payload
