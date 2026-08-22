"""The single business ingress for browser and desktop attachments.

The service accepts an UploadFile-like object and reads it in bounded chunks.
No caller can submit a local path, and no path is included in an AttachmentRef.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import re
from uuid import uuid4

from fleetops.config.application import AttachmentSettings
from fleetops.infrastructure.attachments.mime import (
    MimeRejected,
    sniff_media_type,
    validate_office_package,
)
from fleetops.infrastructure.attachments.models import (
    AttachmentRecord,
    AttachmentRef,
    AttachmentState,
)
from fleetops.infrastructure.persistence.file_artifact import AtomicContentWriter


class AttachmentError(ValueError):
    """Stable, safe-to-display attachment rejection."""

    def __init__(self, code: str, message: str | None = None, *, status: int = 422) -> None:
        self.code = code
        self.status = status
        super().__init__(message or _MESSAGES.get(code, "Attachment request was rejected"))


_MESSAGES = {
    "invalid_request": "Attachment upload request is invalid",
    "upload_in_progress": "Attachment upload is already in progress",
    "idempotency_conflict": "Attachment retry metadata does not match the original upload",
    "too_many_attachments": "Too many attachments",
    "file_too_large": "Attachment exceeds the configured size limit",
    "total_too_large": "Attachments exceed the configured total size limit",
    "empty_file": "Empty files cannot be attached",
    "unsupported_mime": "This file type is not supported",
    "mime_mismatch": "The file content does not match its declared type",
    "draft_invalid": "Draft identifier is invalid",
    "attachment_not_found": "Attachment was not found",
    "attachment_forbidden": "Attachment is not available to this actor",
    "attachment_not_staged": "Attachment is no longer staged",
    "preparation_dependency_missing": "This attachment type is unavailable because its parser is not installed",
    "preparation_failed": "Attachment preparation failed",
    "document_encrypted": "Encrypted documents cannot be prepared safely",
    "preparation_timeout": "Attachment preparation timed out",
}

_DRAFT_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
_IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9_.:-]{8,200}$")


class AttachmentService:
    def __init__(self, root: Path, metadata_store, settings: AttachmentSettings | None = None) -> None:
        self.root = Path(root).expanduser().resolve()
        self.tmp_root = self.root / "tmp"
        self.managed_root = self.root / "managed"
        self._store = metadata_store
        self.settings = settings or AttachmentSettings(_env_file=None)
        self._lock = asyncio.Lock()

    async def stage_upload(
        self,
        upload,
        *,
        actor_id: str,
        draft_id: str,
        source: str,
        declared_media_type: str | None,
        filename: str,
        idempotency_key: str,
        session_id: str | None = None,
    ) -> AttachmentRef:
        """Stream one upload into managed content-addressed storage."""
        self._validate_draft(draft_id)
        if not _IDEMPOTENCY_RE.fullmatch(idempotency_key or ""):
            raise AttachmentError("invalid_request")
        if source not in {"browser_dev", "desktop"}:
            raise AttachmentError("invalid_request")
        safe_name = _safe_filename(filename, self.settings.max_filename_chars)
        if not safe_name:
            raise AttachmentError("invalid_request")
        existing = await self._store.get_attachment_by_idempotency(
            actor_id=actor_id, draft_id=draft_id, idempotency_key=idempotency_key
        )

        if self._lock.locked():
            raise AttachmentError("upload_in_progress", status=409)
        async with self._lock:
            self.tmp_root.mkdir(parents=True, exist_ok=True)
            temporary = self.tmp_root / f"{uuid4().hex}.part"
            digest = hashlib.sha256()
            sample = bytearray()
            byte_count = 0
            try:
                with temporary.open("xb") as stream:
                    while True:
                        chunk = await upload.read(self.settings.chunk_bytes)
                        if not chunk:
                            break
                        byte_count += len(chunk)
                        if byte_count > self.settings.max_file_bytes:
                            raise AttachmentError("file_too_large")
                        digest.update(chunk)
                        if len(sample) < 64 * 1024:
                            sample.extend(chunk[: 64 * 1024 - len(sample)])
                        stream.write(chunk)
                    stream.flush()
                    os.fsync(stream.fileno())
                if byte_count == 0:
                    raise AttachmentError("empty_file")
                media_type = sniff_media_type(
                    bytes(sample), declared=declared_media_type, filename=safe_name
                )
                if media_type.startswith("application/vnd.openxmlformats") and not validate_office_package(temporary, media_type):
                    raise AttachmentError("unsupported_mime")
                digest_hex = digest.hexdigest()
                if existing is not None:
                    if (
                        existing.display_name != safe_name
                        or (existing.declared_media_type or "") != (declared_media_type or "")
                        or existing.source != source
                        or existing.blob_sha256 != digest_hex
                        or existing.byte_count != byte_count
                    ):
                        raise AttachmentError("idempotency_conflict", status=409)
                    return existing.ref()
                storage_key = f"managed/{digest_hex[:2]}/{digest_hex}/content"
                destination = self.root / storage_key
                destination = destination.resolve()
                if self.root not in destination.parents:
                    raise AttachmentError("invalid_request")
                if not destination.exists():
                    def chunks():
                        with temporary.open("rb") as source_stream:
                            while data := source_stream.read(self.settings.chunk_bytes):
                                yield data
                    await asyncio.to_thread(AtomicContentWriter.write_chunks, destination, chunks())
                now = datetime.now(timezone.utc)
                record = AttachmentRecord(
                    attachment_id=f"att_{uuid4().hex}", actor_id=actor_id,
                    draft_id=draft_id, session_id=session_id, state=AttachmentState.STAGED,
                    display_name=safe_name, declared_media_type=declared_media_type,
                    sniffed_media_type=media_type, byte_count=byte_count,
                    blob_sha256=digest_hex, storage_key=storage_key,
                    created_at=now,
                    expires_at=now + timedelta(seconds=self.settings.staging_ttl_seconds),
                    claimed_at=None, source=source, idempotency_key=idempotency_key,
                )
                try:
                    await self._store.create_attachment(record)
                except Exception:
                    # A concurrent idempotent retry may have won the race.
                    winner = await self._store.get_attachment_by_idempotency(
                        actor_id=actor_id, draft_id=draft_id, idempotency_key=idempotency_key
                    )
                    if winner is not None:
                        if (
                            winner.display_name != safe_name
                            or (winner.declared_media_type or "") != (declared_media_type or "")
                            or winner.source != source
                            or winner.blob_sha256 != digest_hex
                            or winner.byte_count != byte_count
                        ):
                            raise AttachmentError("idempotency_conflict", status=409)
                        return winner.ref()
                    raise
                return record.ref()
            except AttachmentError:
                raise
            except (OSError, ValueError) as exc:
                del exc
                raise AttachmentError("invalid_request") from None
            finally:
                temporary.unlink(missing_ok=True)

    async def get(self, attachment_id: str, *, actor_id: str) -> AttachmentRecord:
        record = await self._store.get_attachment(attachment_id)
        if record is None:
            raise AttachmentError("attachment_not_found", status=404)
        if record.actor_id != actor_id:
            raise AttachmentError("attachment_forbidden", status=403)
        if record.state in {AttachmentState.DELETED, AttachmentState.EXPIRED}:
            raise AttachmentError("attachment_not_found", status=404)
        return record

    async def list_staged(self, *, actor_id: str, draft_id: str) -> tuple[AttachmentRef, ...]:
        self._validate_draft(draft_id)
        values = await self._store.list_attachments(actor_id=actor_id, draft_id=draft_id)
        return tuple(item.ref() for item in values if item.state is AttachmentState.STAGED)

    async def validate_for_message(
        self, attachment_ids: tuple[str, ...], *, actor_id: str, session_id: str
    ) -> tuple[AttachmentRecord, ...]:
        """Fail closed before a Run starts; claiming is completed by the Session store."""
        if len(attachment_ids) > self.settings.max_count or len(set(attachment_ids)) != len(attachment_ids):
            raise AttachmentError("too_many_attachments")
        records: list[AttachmentRecord] = []
        total = 0
        now = datetime.now(timezone.utc)
        for attachment_id in attachment_ids:
            record = await self.get(attachment_id, actor_id=actor_id)
            if record.state is not AttachmentState.STAGED:
                raise AttachmentError("attachment_not_staged", status=409)
            if record.expires_at is not None and record.expires_at <= now:
                raise AttachmentError("attachment_not_staged", status=409)
            total += record.byte_count
            if total > self.settings.max_total_bytes:
                raise AttachmentError("total_too_large")
            records.append(record)
        return tuple(records)

    async def release(self, attachment_id: str, *, actor_id: str) -> None:
        storage_key = await self._store.release_staged_attachment(
            attachment_id, actor_id=actor_id, now=datetime.now(timezone.utc)
        )
        if storage_key:
            await self._sweep_blob(storage_key)

    async def expire_staged(self) -> int:
        keys = await self._store.expire_staged_attachments(now=datetime.now(timezone.utc))
        for key in keys:
            await self._sweep_blob(key)
        return len(keys)

    async def sweep_blobs(self) -> int:
        """Retry deletion of due, unreferenced managed blobs."""
        now = datetime.now(timezone.utc)
        due = await self._store.list_due_unreferenced_blobs(now=now)
        removed = 0
        for sha256, storage_key in due:
            path = (self.root / storage_key).resolve()
            if self.root not in path.parents:
                continue
            try:
                path.unlink(missing_ok=True)
                # Attachment rows retain the blob FK for audit/history, so
                # only the managed content is removed here.
                removed += 1
            except OSError:
                # Keep delete_pending_at so the next sweep retries and audit
                # callers can report the stable queue state.
                continue
        return removed

    async def read_bytes(self, record: AttachmentRecord) -> bytes:
        path = (self.root / record.storage_key).resolve()
        if self.root not in path.parents:
            raise AttachmentError("invalid_request")
        try:
            content = await asyncio.to_thread(path.read_bytes)
        except OSError:
            raise AttachmentError("attachment_not_found", status=404) from None
        if hashlib.sha256(content).hexdigest() != record.blob_sha256:
            raise AttachmentError("invalid_request")
        return content

    async def _sweep_blob(self, storage_key: str) -> None:
        path = (self.root / storage_key).resolve()
        if self.root in path.parents:
            path.unlink(missing_ok=True)

    @staticmethod
    def _validate_draft(draft_id: str) -> None:
        if not _DRAFT_RE.fullmatch(draft_id or ""):
            raise AttachmentError("draft_invalid")


def _safe_filename(value: str, limit: int) -> str:
    # Display-only label: never used to form a storage path.
    value = str(value or "").replace("\x00", "")
    value = "".join(char for char in value if ord(char) >= 32 and ord(char) != 127)
    value = value.replace("\\", "/").rsplit("/", 1)[-1].strip(" .")
    return value[:limit]
