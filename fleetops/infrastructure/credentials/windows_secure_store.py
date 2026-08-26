"""Windows DPAPI-backed credential storage for the single-user desktop app."""

from __future__ import annotations

import asyncio
import ctypes
import hashlib
import json
import os
import sys
from ctypes import wintypes
from pathlib import Path
from uuid import uuid4

from fleetops.application.ports.credential_store import (
    CredentialKind,
    ResolvedCredential,
)
from fleetops.domain.machine import CredentialRef


_CRYPTPROTECT_UI_FORBIDDEN = 0x1


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


class WindowsSecureCredentialStore:
    """Stores encrypted, versioned records without secret-bearing sidecar JSON."""

    def __init__(self, root: Path) -> None:
        if sys.platform != "win32":
            raise RuntimeError("Windows SecureCredentialStore requires Windows DPAPI")
        self.root = root.expanduser().resolve()
        self._lock = asyncio.Lock()

    async def resolve(self, reference: CredentialRef) -> ResolvedCredential:
        async with self._lock:
            return await asyncio.to_thread(self._resolve_sync, reference)

    async def put(
        self, ref: str, kind: CredentialKind, secret: str, *, passphrase: str | None = None
    ) -> CredentialRef:
        if not ref.strip() or not secret:
            raise ValueError("credential reference and secret must not be blank")
        async with self._lock:
            return await asyncio.to_thread(self._put_sync, ref, kind, secret, passphrase)

    async def remove(self, reference: CredentialRef) -> None:
        async with self._lock:
            await asyncio.to_thread(self._remove_sync, reference)

    def _resolve_sync(self, reference: CredentialRef) -> ResolvedCredential:
        path = self._path(reference.ref)
        if not path.exists():
            raise KeyError("credential reference is missing or stale")
        payload = json.loads(_unprotect(path.read_bytes()).decode("utf-8"))
        if payload.get("version") != reference.version or payload.get("ref") != reference.ref:
            raise KeyError("credential reference is missing or stale")
        return ResolvedCredential(
            CredentialKind(str(payload["kind"])),
            str(payload["secret"]),
            str(payload["passphrase"]) if payload.get("passphrase") else None,
        )

    def _put_sync(
        self, ref: str, kind: CredentialKind, secret: str, passphrase: str | None
    ) -> CredentialRef:
        self.root.mkdir(parents=True, exist_ok=True)
        path = self._path(ref)
        version = 1
        if path.exists():
            try:
                prior = json.loads(_unprotect(path.read_bytes()).decode("utf-8"))
                version = int(prior.get("version", 0)) + 1
            except Exception as exc:
                raise RuntimeError("secure credential record is unreadable") from exc
        plaintext = json.dumps(
            {"ref": ref, "version": version, "kind": kind.value, "secret": secret,
             "passphrase": passphrase},
            ensure_ascii=True, separators=(",", ":"),
        ).encode("utf-8")
        encrypted = _protect(plaintext)
        temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
        try:
            with temporary.open("xb") as stream:
                stream.write(encrypted)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        return CredentialRef(ref=ref, version=version)

    def _remove_sync(self, reference: CredentialRef) -> None:
        path = self._path(reference.ref)
        if not path.exists():
            return
        self._resolve_sync(reference)
        path.unlink()

    def _path(self, ref: str) -> Path:
        digest = hashlib.sha256(ref.encode("utf-8")).hexdigest()
        return self.root / f"{digest}.dpapi"


def _protect(value: bytes) -> bytes:
    source = ctypes.create_string_buffer(value)
    source_blob = _DataBlob(len(value), ctypes.cast(source, ctypes.POINTER(ctypes.c_byte)))
    target_blob = _DataBlob()
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    if not crypt32.CryptProtectData(
        ctypes.byref(source_blob), None, None, None, None, _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(target_blob),
    ):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(target_blob.pbData, target_blob.cbData)
    finally:
        kernel32.LocalFree(target_blob.pbData)


def _unprotect(value: bytes) -> bytes:
    source = ctypes.create_string_buffer(value)
    source_blob = _DataBlob(len(value), ctypes.cast(source, ctypes.POINTER(ctypes.c_byte)))
    target_blob = _DataBlob()
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    if not crypt32.CryptUnprotectData(
        ctypes.byref(source_blob), None, None, None, None, _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(target_blob),
    ):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(target_blob.pbData, target_blob.cbData)
    finally:
        kernel32.LocalFree(target_blob.pbData)
