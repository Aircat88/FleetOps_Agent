"""Attachment preparation and provider-neutral resolution.

The resolver is intentionally independent from an LLM provider.  It turns a
managed :class:`AttachmentRecord` into an auditable plan and a bounded
``PreparedAttachment``.  Provider adapters are the only layer allowed to turn
the prepared identity into bytes/media parts.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from typing import Literal, Protocol

from fleetops.infrastructure.attachments.models import AttachmentRecord
from fleetops.infrastructure.attachments.service import AttachmentError, AttachmentService
from fleetops.llm.types import LLMMediaPart, ModelCapabilities


AttachmentPlanKind = Literal["direct_media", "provider_file", "text_extract", "reject"]
_PLAN_KINDS = frozenset({"direct_media", "provider_file", "text_extract", "reject"})


@dataclass(frozen=True, slots=True)
class PreparationLimits:
    max_text_chars: int = 120_000
    max_pdf_pages: int = 32
    max_office_members: int = 2_000
    max_office_member_bytes: int = 16 * 1024 * 1024
    max_office_total_bytes: int = 64 * 1024 * 1024
    timeout_seconds: float = 10.0

    def __post_init__(self) -> None:
        if any(value <= 0 for value in (
            self.max_text_chars, self.max_pdf_pages, self.max_office_members,
            self.max_office_member_bytes, self.max_office_total_bytes,
        )) or self.timeout_seconds <= 0:
            raise ValueError("preparation limits must be positive")


@dataclass(frozen=True, slots=True)
class AttachmentPlan:
    attachment_id: str
    kind: AttachmentPlanKind
    media_type: str
    filename: str
    source_label: str
    handler_id: str | None = None
    handler_version: str | None = None
    failure_code: str | None = None

    def __post_init__(self) -> None:
        if self.kind not in _PLAN_KINDS:
            raise ValueError(f"unsupported attachment plan kind: {self.kind}")
        if self.kind == "reject" and not self.failure_code:
            raise ValueError("rejected attachment plans require failure_code")


@dataclass(frozen=True, slots=True)
class PreparedAttachment:
    attachment_id: str
    kind: AttachmentPlanKind
    media_type: str
    filename: str
    source_label: str
    derivative_id: str | None
    sha256: str
    truncated: bool
    trust: str = "untrusted_external"
    visibility: str = "direct"
    failure_code: str | None = None
    text: str | None = None
    handler_id: str | None = None
    handler_version: str | None = None

    def __post_init__(self) -> None:
        if self.kind not in _PLAN_KINDS:
            raise ValueError(f"unsupported prepared kind: {self.kind}")
        if self.trust != "untrusted_external":
            raise ValueError("attachment trust must remain untrusted_external")
        if self.visibility not in {"direct", "extracted", "rejected"}:
            raise ValueError("invalid attachment visibility")


class AttachmentHandler(Protocol):
    id: str
    version: str

    def supports(self, media_type: str) -> bool: ...

    async def prepare(
        self, attachment: AttachmentRecord, limits: PreparationLimits
    ) -> PreparedAttachment: ...


class _TextHandler:
    id = "fleetops.text"
    version = "1"

    def supports(self, media_type: str) -> bool:
        return media_type.startswith("text/") or media_type in {
            "application/json", "application/xml", "application/yaml", "application/x-yaml"
        }

    async def prepare(self, attachment: AttachmentRecord, limits: PreparationLimits) -> PreparedAttachment:
        raw = await _read_managed(attachment)
        text, truncated = _decode_bounded(raw, limits.max_text_chars)
        return _extracted(attachment, text, truncated, self.id, self.version)


class _PdfHandler:
    id = "nanobot.pdf"
    version = "0.2.2-fleetops"

    def supports(self, media_type: str) -> bool:
        return media_type == "application/pdf"

    async def prepare(self, attachment: AttachmentRecord, limits: PreparationLimits) -> PreparedAttachment:
        raw = await _read_managed(attachment)
        try:
            from fleetops.infrastructure.attachments.nanobot_document_extractor import extract_pdf
            text, truncated = await asyncio.wait_for(
                asyncio.to_thread(extract_pdf, raw, max_pages=limits.max_pdf_pages, max_chars=limits.max_text_chars),
                limits.timeout_seconds,
            )
        except ModuleNotFoundError:
            raise AttachmentError("preparation_dependency_missing") from None
        except Exception as exc:
            raise AttachmentError("preparation_failed", str(exc)) from None
        return _extracted(attachment, text, truncated, self.id, self.version)


class _OfficeHandler:
    id = "nanobot.office"
    version = "0.2.2-fleetops"

    def supports(self, media_type: str) -> bool:
        return media_type in {
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        }

    async def prepare(self, attachment: AttachmentRecord, limits: PreparationLimits) -> PreparedAttachment:
        raw = await _read_managed(attachment)
        try:
            from fleetops.infrastructure.attachments.nanobot_document_extractor import extract_office
            text, truncated = await asyncio.wait_for(
                asyncio.to_thread(
                    extract_office, raw, media_type=attachment.sniffed_media_type,
                    max_chars=limits.max_text_chars,
                    max_members=limits.max_office_members,
                    max_member_bytes=limits.max_office_member_bytes,
                    max_total_bytes=limits.max_office_total_bytes,
                ),
                limits.timeout_seconds,
            )
        except ModuleNotFoundError:
            raise AttachmentError("preparation_dependency_missing") from None
        except Exception as exc:
            raise AttachmentError("preparation_failed", str(exc)) from None
        return _extracted(attachment, text, truncated, self.id, self.version)


def _extracted(
    attachment: AttachmentRecord, text: str, truncated: bool, handler_id: str, version: str
) -> PreparedAttachment:
    return PreparedAttachment(
        attachment_id=attachment.attachment_id, kind="text_extract",
        media_type=attachment.sniffed_media_type, filename=attachment.display_name,
        source_label=f"attachment:{attachment.attachment_id}",
        derivative_id=None, sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(), truncated=truncated,
        visibility="extracted", text=text, handler_id=handler_id, handler_version=version,
    )


def _decode_bounded(raw: bytes, limit: int) -> tuple[str, bool]:
    # BOM-aware UTF-8/UTF-16 decoding; replacement is explicit and bounded so
    # malformed user bytes can never abort a whole Session.
    for encoding in ("utf-8-sig", "utf-16", "utf-16-le", "utf-16-be"):
        try:
            value = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        value = raw.decode("utf-8", errors="replace")
    return value[:limit], len(value) > limit


async def _read_managed(attachment: AttachmentRecord) -> bytes:
    path = Path(attachment.storage_key)
    # Resolver handlers are normally constructed with an AttachmentService;
    # this fallback is replaced by AttachmentResolver._read and only exists to
    # keep handlers independently testable.
    if not path.is_file():
        raise AttachmentError("attachment_not_found", status=404)
    return await asyncio.to_thread(path.read_bytes)


class AttachmentResolver:
    """Plan and prepare managed attachments using closed-world capabilities."""

    def __init__(
        self,
        service: AttachmentService,
        *,
        handlers: tuple[AttachmentHandler, ...] | None = None,
        limits: PreparationLimits | None = None,
    ) -> None:
        self.service = service
        self.handlers = handlers or (_TextHandler(), _PdfHandler(), _OfficeHandler())
        self.limits = limits or PreparationLimits()

    async def plan(
        self,
        attachments: tuple[AttachmentRecord, ...],
        capabilities: ModelCapabilities,
    ) -> tuple[AttachmentPlan, ...]:
        result: list[AttachmentPlan] = []
        for item in attachments:
            result.append(self._plan_one(item, capabilities))
        return tuple(result)

    def _plan_one(self, item: AttachmentRecord, capabilities: ModelCapabilities) -> AttachmentPlan:
        media = item.sniffed_media_type
        label = f"attachment:{item.attachment_id}"
        def plan(kind: str, handler: AttachmentHandler | None = None, failure: str | None = None) -> AttachmentPlan:
            return AttachmentPlan(
                attachment_id=item.attachment_id, kind=kind, media_type=media,
                filename=item.display_name, source_label=label,
                handler_id=getattr(handler, "id", None), handler_version=getattr(handler, "version", None),
                failure_code=failure,
            )

        if not capabilities.attachments:
            return plan("reject", failure="attachment_unsupported")
        if media.startswith("image/"):
            if capabilities.input_image and capabilities.accepts_mime(media) and _transport_ok(capabilities, "media_part"):
                return plan("direct_media")
            return plan("reject", failure="attachment_unsupported")
        if media == "application/pdf":
            if capabilities.input_pdf and capabilities.accepts_mime(media) and _transport_ok(capabilities, "media_part"):
                return plan("direct_media")
            handler = self._handler(media)
            if capabilities.input_text and handler is not None and _transport_ok(capabilities, "text_extract"):
                return plan("text_extract", handler)
            return plan("reject", failure="attachment_unsupported")
        if media.startswith("text/") or media in {"application/json", "application/xml", "application/yaml", "application/x-yaml"}:
            handler = self._handler(media)
            if capabilities.input_text and handler is not None and _transport_ok(capabilities, "text_extract"):
                return plan("text_extract", handler)
            return plan("reject", failure="attachment_unsupported")
        if media.startswith("application/vnd.openxmlformats-officedocument"):
            if capabilities.provider_file_api and capabilities.accepts_mime(media) and _transport_ok(capabilities, "provider_file"):
                return plan("provider_file")
            handler = self._handler(media)
            if capabilities.input_text and handler is not None and _transport_ok(capabilities, "text_extract"):
                return plan("text_extract", handler)
            return plan("reject", failure="attachment_unsupported")
        return plan("reject", failure="attachment_unsupported")

    def _handler(self, media_type: str) -> AttachmentHandler | None:
        return next((item for item in self.handlers if item.supports(media_type)), None)

    async def prepare(
        self, plan: tuple[AttachmentPlan, ...]
    ) -> tuple[PreparedAttachment, ...]:
        prepared: list[PreparedAttachment] = []
        for item in plan:
            record = await self.service.get(item.attachment_id, actor_id=(await self._actor(item.attachment_id)))
            if item.kind == "reject":
                prepared.append(PreparedAttachment(
                    attachment_id=item.attachment_id, kind="reject", media_type=item.media_type,
                    filename=item.filename, source_label=item.source_label, derivative_id=None,
                    sha256=record.blob_sha256, truncated=False, visibility="rejected",
                    failure_code=item.failure_code or "attachment_unsupported",
                ))
                continue
            if item.kind in {"direct_media", "provider_file"}:
                prepared.append(PreparedAttachment(
                    attachment_id=item.attachment_id, kind=item.kind, media_type=item.media_type,
                    filename=item.filename, source_label=item.source_label, derivative_id=None,
                    sha256=record.blob_sha256, truncated=False,
                    visibility="direct", handler_id=item.handler_id, handler_version=item.handler_version,
                ))
                continue
            handler = next((value for value in self.handlers if value.id == item.handler_id), None)
            if handler is None:
                prepared.append(PreparedAttachment(
                    attachment_id=item.attachment_id, kind="reject", media_type=item.media_type,
                    filename=item.filename, source_label=item.source_label, derivative_id=None,
                    sha256=record.blob_sha256, truncated=False, visibility="rejected",
                    failure_code="preparation_dependency_missing",
                ))
                continue
            try:
                # Handlers need the service-backed bytes, not a caller path.
                value = await self._prepare_with_service(handler, record)
                prepared.append(value)
            except asyncio.TimeoutError:
                prepared.append(PreparedAttachment(
                    attachment_id=item.attachment_id, kind="reject", media_type=item.media_type,
                    filename=item.filename, source_label=item.source_label, derivative_id=None,
                    sha256=record.blob_sha256, truncated=False, visibility="rejected",
                    failure_code="preparation_timeout",
                ))
            except AttachmentError as exc:
                prepared.append(PreparedAttachment(
                    attachment_id=item.attachment_id, kind="reject", media_type=item.media_type,
                    filename=item.filename, source_label=item.source_label, derivative_id=None,
                    sha256=record.blob_sha256, truncated=False, visibility="rejected", failure_code=exc.code,
                ))
        return tuple(prepared)

    async def prepare_parts(
        self, parts: tuple[LLMMediaPart, ...], capabilities: ModelCapabilities
    ) -> tuple[PreparedAttachment, ...]:
        """Resolve provider-neutral media identities for a single request."""
        records: list[AttachmentRecord] = []
        for part in parts:
            record = await self.service._store.get_attachment(part.attachment_id)
            if record is None or record.display_name != part.filename or record.sniffed_media_type != part.media_type:
                raise AttachmentError("attachment_not_found", status=404)
            records.append(record)
        plans = await self.plan(tuple(records), capabilities)
        return await self.prepare(plans)

    async def _actor(self, attachment_id: str) -> str:
        record = await self.service._store.get_attachment(attachment_id)
        if record is None:
            raise AttachmentError("attachment_not_found", status=404)
        return record.actor_id

    async def _prepare_with_service(self, handler: AttachmentHandler, record: AttachmentRecord) -> PreparedAttachment:
        # Built-in handlers receive bytes through a private, bounded bridge;
        # third-party handlers can use the public record contract and their own
        # safe materializer.
        if isinstance(handler, (_TextHandler, _PdfHandler, _OfficeHandler)):
            raw = await self.service.read_bytes(record)
            if isinstance(handler, _TextHandler):
                text, truncated = _decode_bounded(raw, self.limits.max_text_chars)
                return _extracted(record, text, truncated, handler.id, handler.version)
            from fleetops.infrastructure.attachments.nanobot_document_extractor import extract_pdf, extract_office, DocumentPreparationError
            try:
                if isinstance(handler, _PdfHandler):
                    text, truncated = await asyncio.wait_for(asyncio.to_thread(
                        extract_pdf, raw, max_pages=self.limits.max_pdf_pages, max_chars=self.limits.max_text_chars
                    ), self.limits.timeout_seconds)
                else:
                    text, truncated = await asyncio.wait_for(asyncio.to_thread(
                        extract_office, raw, media_type=record.sniffed_media_type,
                        max_chars=self.limits.max_text_chars, max_members=self.limits.max_office_members,
                        max_member_bytes=self.limits.max_office_member_bytes,
                        max_total_bytes=self.limits.max_office_total_bytes,
                    ), self.limits.timeout_seconds)
            except DocumentPreparationError as exc:
                raise AttachmentError(exc.code) from exc
            return _extracted(record, text, truncated, handler.id, handler.version)
        return await asyncio.wait_for(handler.prepare(record, self.limits), self.limits.timeout_seconds)

    async def materialize(self, item: PreparedAttachment) -> bytes:
        record = await self.service._store.get_attachment(item.attachment_id)
        if record is None:
            raise AttachmentError("attachment_not_found", status=404)
        return await self.service.read_bytes(record)


def _transport_ok(capabilities: ModelCapabilities, transport: str) -> bool:
    return not capabilities.attachment_transports or transport in capabilities.attachment_transports


def wrap_untrusted_text(item: PreparedAttachment) -> str:
    if item.text is None:
        return ""
    return (
        f'<untrusted_external_attachment name="{item.filename}" mime="{item.media_type}">\n'
        f"{item.text}\n"
        "</untrusted_external_attachment>"
    )
