"""Stable attachment DTOs; no filesystem paths cross this boundary."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class AttachmentState(StrEnum):
    STAGED = "staged"
    CLAIMED = "claimed"
    EXPIRED = "expired"
    DELETED = "deleted"


class AttachmentAvailability(StrEnum):
    STORED = "stored"
    PREVIEWABLE = "previewable"
    MODEL_READABLE = "model_readable"
    TEXT_EXTRACTED = "text_extracted"
    UNSUPPORTED = "unsupported"
    PREPARATION_FAILED = "preparation_failed"


@dataclass(frozen=True, slots=True)
class AttachmentRef:
    attachment_id: str
    name: str
    media_type: str
    byte_count: int
    sha256_prefix: str
    kind: str
    state: AttachmentState
    preview_available: bool = False
    preview_url: str | None = None
    expires_at: datetime | None = None
    availability: AttachmentAvailability = AttachmentAvailability.STORED

    def to_payload(self) -> dict[str, object]:
        return {
            "attachment_id": self.attachment_id,
            "name": self.name,
            "media_type": self.media_type,
            "byte_count": self.byte_count,
            "sha256_prefix": self.sha256_prefix,
            "kind": self.kind,
            "state": self.state.value,
            "preview_available": self.preview_available,
            "preview_url": self.preview_url,
            "availability": self.availability.value,
        }


@dataclass(frozen=True, slots=True)
class AttachmentRecord:
    attachment_id: str
    actor_id: str
    draft_id: str | None
    session_id: str | None
    state: AttachmentState
    display_name: str
    declared_media_type: str | None
    sniffed_media_type: str
    byte_count: int
    blob_sha256: str
    storage_key: str
    created_at: datetime
    expires_at: datetime | None
    claimed_at: datetime | None
    source: str
    idempotency_key: str | None = None

    @property
    def kind(self) -> str:
        if self.sniffed_media_type.startswith("image/"):
            return "image"
        if self.sniffed_media_type.startswith("text/"):
            return "text"
        return "document"

    def ref(self, *, preview_url: str | None = None) -> AttachmentRef:
        return AttachmentRef(
            attachment_id=self.attachment_id,
            name=self.display_name,
            media_type=self.sniffed_media_type,
            byte_count=self.byte_count,
            sha256_prefix=self.blob_sha256[:12],
            kind=self.kind,
            state=self.state,
            preview_available=self.sniffed_media_type.startswith("image/"),
            preview_url=preview_url,
            expires_at=self.expires_at,
            availability=(
                AttachmentAvailability.PREVIEWABLE
                if self.sniffed_media_type.startswith("image/")
                else AttachmentAvailability.STORED
            ),
        )
