"""Managed attachment snapshotting and bounded, structure-preserving extraction."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import io
import os
from pathlib import Path
import re
from uuid import uuid4

from fleetops.domain.knowledge import (
    ExtractedKnowledgeSource, KnowledgeSourceSnapshot, SourcePreflight,
)
from fleetops.infrastructure.attachments.models import AttachmentState
from fleetops.infrastructure.attachments.service import AttachmentError, AttachmentService
from fleetops.infrastructure.attachments.nanobot_document_extractor import DocumentPreparationError


_TEXT_TYPES = {
    "text/plain", "text/markdown", "text/csv", "text/html", "text/xml", "text/yaml",
    "text/x-python", "text/x-shellscript", "application/json", "application/xml",
    "application/yaml", "application/x-yaml",
}
_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
_SUPPORTED = _TEXT_TYPES | {"application/pdf", _DOCX, _XLSX, _PPTX}
_MAX_CHARS = 5_000_000
_MAX_PDF_PAGES = 2_000


class KnowledgeSourceError(RuntimeError):
    def __init__(self, code: str, message: str = "Knowledge source cannot be processed.") -> None:
        self.code = code
        super().__init__(message)


class ManagedKnowledgeSource:
    """Copies only actor-owned staged attachments into plugin-owned storage."""

    def __init__(self, attachments: AttachmentService, root: Path) -> None:
        self._attachments = attachments
        self._root = Path(root).resolve()
        self._sources = self._root / "sources"

    async def preflight(self, attachment_id: str, actor_id: str) -> SourcePreflight:
        try:
            record = await self._attachments.get(attachment_id, actor_id=actor_id)
        except AttachmentError as exc:
            raise KnowledgeSourceError(exc.code, "The selected attachment is unavailable.") from exc
        if record.state is not AttachmentState.STAGED:
            raise KnowledgeSourceError("attachment_not_staged", "The selected attachment must still be staged.")
        if record.sniffed_media_type not in _SUPPORTED:
            raise KnowledgeSourceError("knowledge_type_unsupported", "This file type cannot provide extractable knowledge text.")
        if record.byte_count > 20 * 1024 * 1024:
            raise KnowledgeSourceError("knowledge_file_too_large", "Knowledge files are limited to 20 MiB.")
        if record.sniffed_media_type == "application/pdf" and not _pdf_parser_available():
            raise KnowledgeSourceError(
                "knowledge_pdf_parser_unavailable",
                "PDF import requires the pypdf knowledge dependency.",
            )
        return SourcePreflight(
            attachment_id=attachment_id, display_name=record.display_name,
            media_type=record.sniffed_media_type, byte_count=record.byte_count,
            source_sha256=record.blob_sha256, parser_id=_parser_id(record.sniffed_media_type),
        )

    async def persist(self, attachment_id: str, actor_id: str) -> KnowledgeSourceSnapshot:
        preflight = await self.preflight(attachment_id, actor_id)
        record = await self._attachments.get(attachment_id, actor_id=actor_id)
        raw = await self._attachments.read_bytes(record)
        digest = hashlib.sha256(raw).hexdigest()
        if digest != preflight.source_sha256:
            raise KnowledgeSourceError("source_digest_mismatch")
        relative = f"sources/{digest}.bin"
        target = (self._root / relative).resolve()
        if self._root not in target.parents:
            raise KnowledgeSourceError("source_path_invalid")
        await asyncio.to_thread(self._write_once, target, raw)
        return KnowledgeSourceSnapshot(
            source_sha256=digest, storage_key=relative, media_type=preflight.media_type,
            byte_count=len(raw), display_name=preflight.display_name,
            created_at=datetime.now(timezone.utc),
        )

    async def extract(self, snapshot: KnowledgeSourceSnapshot) -> ExtractedKnowledgeSource:
        path = (self._root / snapshot.storage_key).resolve()
        if self._root not in path.parents or not path.is_file():
            raise KnowledgeSourceError("knowledge_source_missing")
        raw = await asyncio.to_thread(path.read_bytes)
        if hashlib.sha256(raw).hexdigest() != snapshot.source_sha256:
            raise KnowledgeSourceError("source_digest_mismatch")
        try:
            sections = await asyncio.to_thread(_extract_sections, raw, snapshot.media_type)
        except KnowledgeSourceError:
            raise
        except DocumentPreparationError as exc:
            raise KnowledgeSourceError(exc.code) from exc
        except Exception as exc:
            raise KnowledgeSourceError("knowledge_extraction_failed") from exc
        if not sections:
            raise KnowledgeSourceError("knowledge_text_empty", "The file has no extractable text.")
        text = "\n".join(value[2] for value in sections)
        if len(text) > _MAX_CHARS:
            raise KnowledgeSourceError("knowledge_character_limit")
        return ExtractedKnowledgeSource(
            snapshot=snapshot, parser_id=_parser_id(snapshot.media_type), parser_version="1",
            sections=tuple(sections), text_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        )

    async def purge(self, snapshot: KnowledgeSourceSnapshot) -> None:
        path = (self._root / snapshot.storage_key).resolve()
        if self._root in path.parents:
            await asyncio.to_thread(path.unlink, missing_ok=True)

    async def collect_unreferenced(self, referenced_storage_keys: tuple[str, ...]) -> None:
        """Remove only plugin-owned snapshots left behind before a job was committed."""
        await asyncio.to_thread(self._collect_unreferenced, set(referenced_storage_keys))

    def _collect_unreferenced(self, referenced_storage_keys: set[str]) -> None:
        self._sources.mkdir(parents=True, exist_ok=True)
        for path in self._sources.iterdir():
            if not path.is_file():
                continue
            relative = path.relative_to(self._root).as_posix()
            if path.suffix == ".part" or (path.suffix == ".bin" and relative not in referenced_storage_keys):
                path.unlink(missing_ok=True)

    @staticmethod
    def _write_once(path: Path, raw: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            return
        temporary = path.with_name(f".{path.name}.{uuid4().hex}.part")
        try:
            with temporary.open("xb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.replace(temporary, path)
            except FileExistsError:
                pass
        finally:
            temporary.unlink(missing_ok=True)


def _parser_id(media_type: str) -> str:
    return {
        "application/pdf": "pypdf", _DOCX: "python-docx", _XLSX: "openpyxl", _PPTX: "python-pptx",
    }.get(media_type, "utf8-text")


def _pdf_parser_available() -> bool:
    try:
        import pypdf  # noqa: F401
    except ImportError:
        return False
    return True


def _normal(value: object) -> str:
    return re.sub(r"[\t \u00a0]+", " ", str(value)).replace("\r\n", "\n").replace("\r", "\n").strip()


def _extract_sections(raw: bytes, media_type: str) -> list[tuple[str, str, str]]:
    if media_type in _TEXT_TYPES:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise KnowledgeSourceError("knowledge_text_invalid") from exc
        if media_type == "text/markdown":
            return _markdown_sections(text)
        blocks = [block.strip() for block in re.split(r"\n\s*\n", text) if block.strip()]
        return [(f"段落 {index}", "", _normal(block)) for index, block in enumerate(blocks, 1) if _normal(block)]
    if media_type == "application/pdf":
        try:
            from pypdf import PdfReader
        except ImportError as exc:
            raise KnowledgeSourceError("knowledge_pdf_parser_unavailable") from exc
        reader = PdfReader(io.BytesIO(raw), strict=False)
        if reader.is_encrypted:
            raise DocumentPreparationError("document_encrypted")
        if len(reader.pages) > _MAX_PDF_PAGES:
            raise KnowledgeSourceError("knowledge_page_limit")
        result = []
        for index, page in enumerate(reader.pages, 1):
            text = _normal(page.extract_text() or "")
            if text:
                result.append((f"第 {index} 页", "", text))
        return result
    if media_type == _DOCX:
        from docx import Document
        document = Document(io.BytesIO(raw))
        result: list[tuple[str, str, str]] = []
        heading_path: list[str] = []
        body: list[str] = []
        def flush() -> None:
            value = _normal("\n".join(body))
            if value:
                label = " / ".join(heading_path) or f"段落 {len(result) + 1}"
                result.append((label, heading_path[-1] if heading_path else "", value))
            body.clear()
        for paragraph in document.paragraphs:
            value = _normal(paragraph.text)
            if not value:
                continue
            style = str(getattr(paragraph.style, "name", ""))
            if style.lower().startswith("heading"):
                flush()
                level = int(re.search(r"\d+", style).group()) if re.search(r"\d+", style) else 1
                heading_path[level - 1:] = [value]
            else:
                body.append(value)
        for table in document.tables:
            body.extend(" | ".join(_normal(cell.text) for cell in row.cells) for row in table.rows)
        flush()
        return result
    if media_type == _XLSX:
        from openpyxl import load_workbook
        workbook = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        result = []
        try:
            for sheet in workbook.worksheets:
                buffer: list[str] = []
                start = 1
                for row_number, row in enumerate(sheet.iter_rows(values_only=True), 1):
                    value = _normal(" | ".join("" if item is None else str(item) for item in row))
                    if value:
                        buffer.append(value)
                    if len(buffer) >= 100:
                        result.append((f"{sheet.title} / 行 {start}-{row_number}", sheet.title, "\n".join(buffer)))
                        buffer, start = [], row_number + 1
                if buffer:
                    result.append((f"{sheet.title} / 行 {start}-{row_number}", sheet.title, "\n".join(buffer)))
        finally:
            workbook.close()
        return result
    if media_type == _PPTX:
        from pptx import Presentation
        deck = Presentation(io.BytesIO(raw))
        result = []
        for index, slide in enumerate(deck.slides, 1):
            values = [_normal(shape.text) for shape in slide.shapes if hasattr(shape, "text") and _normal(shape.text)]
            if values:
                result.append((f"第 {index} 张幻灯片", values[0][:240], "\n".join(values)))
        return result
    raise KnowledgeSourceError("knowledge_type_unsupported")


def _markdown_sections(text: str) -> list[tuple[str, str, str]]:
    """Keep Markdown heading paths as stable citation locations."""
    result: list[tuple[str, str, str]] = []
    heading_path: list[str] = []
    body: list[str] = []

    def flush() -> None:
        value = _normal("\n".join(body))
        if value:
            result.append((
                " / ".join(heading_path) or f"段落 {len(result) + 1}",
                heading_path[-1] if heading_path else "",
                value,
            ))
        body.clear()

    for line in text.splitlines():
        match = re.match(r"^(#{1,6})\s+(.+?)\s*#*\s*$", line)
        if match is None:
            body.append(line)
            continue
        flush()
        level = len(match.group(1))
        heading_path[level - 1:] = [_normal(match.group(2))]
    flush()
    return result
