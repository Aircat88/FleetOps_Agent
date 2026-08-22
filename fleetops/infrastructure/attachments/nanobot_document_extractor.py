"""Bounded document extraction behaviour vendored from nanobot 0.2.2.

Source: ``nanobot/utils/document.py`` (nanobot-ai 0.2.2, MIT).  FleetOps
keeps the safety envelope (bounded pages/characters and Office ZIP limits) and
exposes byte-oriented wrappers so a managed attachment never leaks a local
path into the model boundary.
"""

from __future__ import annotations

from dataclasses import dataclass
import io
import re
from zipfile import BadZipFile, ZipFile
from xml.etree import ElementTree


class DocumentPreparationError(RuntimeError):
    def __init__(self, code: str, message: str | None = None) -> None:
        self.code = code
        super().__init__(message or code)


@dataclass
class _TextCollector:
    max_chars: int
    chunks: list[str]
    length: int = 0
    truncated: bool = False

    def add(self, value: object) -> None:
        if self.truncated:
            return
        text = str(value)
        remaining = self.max_chars - self.length
        if remaining <= 0:
            self.truncated = True
            return
        if len(text) > remaining:
            self.chunks.append(text[:remaining])
            self.length += remaining
            self.truncated = True
        else:
            self.chunks.append(text)
            self.length += len(text)

    def result(self) -> tuple[str, bool]:
        return "".join(self.chunks), self.truncated


def extract_pdf(raw: bytes, *, max_pages: int = 32, max_chars: int = 120_000) -> tuple[str, bool]:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise DocumentPreparationError("preparation_dependency_missing") from exc
    try:
        reader = PdfReader(io.BytesIO(raw), strict=False)
        if getattr(reader, "is_encrypted", False):
            raise DocumentPreparationError("document_encrypted")
        collector = _TextCollector(max_chars, [])
        for index, page in enumerate(reader.pages):
            if index >= max_pages:
                collector.truncated = True
                break
            collector.add(page.extract_text() or "")
            collector.add("\n")
            if collector.truncated:
                break
        return collector.result()
    except DocumentPreparationError:
        raise
    except Exception as exc:
        raise DocumentPreparationError("preparation_failed") from exc


def extract_office(
    raw: bytes,
    *,
    media_type: str,
    max_chars: int = 120_000,
    max_members: int = 2_000,
    max_member_bytes: int = 16 * 1024 * 1024,
    max_total_bytes: int = 64 * 1024 * 1024,
) -> tuple[str, bool]:
    expected = {
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "word/",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xl/",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation": "ppt/",
    }.get(media_type)
    if expected is None:
        raise DocumentPreparationError("unsupported_mime")
    try:
        archive = ZipFile(io.BytesIO(raw))
    except (BadZipFile, OSError) as exc:
        raise DocumentPreparationError("document_invalid") from exc
    with archive:
        infos = archive.infolist()
        if len(infos) > max_members:
            raise DocumentPreparationError("office_member_limit")
        total = 0
        selected: list[tuple[str, bytes]] = []
        names = {item.filename for item in infos}
        if "[Content_Types].xml" not in names or not any(item.filename.startswith(expected) for item in infos):
            raise DocumentPreparationError("document_invalid")
        for info in infos:
            if info.flag_bits & 0x1:
                raise DocumentPreparationError("document_encrypted")
            if info.file_size > max_member_bytes:
                raise DocumentPreparationError("office_member_limit")
            total += info.file_size
            if total > max_total_bytes:
                raise DocumentPreparationError("office_total_limit")
            if info.filename.startswith(expected) and info.filename.endswith((".xml", ".rels")):
                selected.append((info.filename, archive.read(info)))
        collector = _TextCollector(max_chars, [])
        try:
            if media_type.endswith("wordprocessingml.document"):
                from docx import Document
                document = Document(io.BytesIO(raw))
                for paragraph in document.paragraphs:
                    collector.add(paragraph.text)
                    collector.add("\n")
                for table in document.tables:
                    for row in table.rows:
                        collector.add(" | ".join(cell.text for cell in row.cells))
                        collector.add("\n")
                return collector.result()
            if media_type.endswith("spreadsheetml.sheet"):
                from openpyxl import load_workbook
                workbook = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
                for sheet in workbook.worksheets:
                    for row in sheet.iter_rows(values_only=True):
                        collector.add(" | ".join("" if value is None else str(value) for value in row))
                        collector.add("\n")
                        if collector.truncated:
                            break
                    if collector.truncated:
                        break
                workbook.close()
                return collector.result()
            from pptx import Presentation
            presentation = Presentation(io.BytesIO(raw))
            for slide in presentation.slides:
                for shape in slide.shapes:
                    if hasattr(shape, "text"):
                        collector.add(shape.text)
                        collector.add("\n")
            return collector.result()
        except ImportError as exc:
            raise DocumentPreparationError("preparation_dependency_missing") from exc
        except Exception as exc:
            raise DocumentPreparationError("document_invalid") from exc

        # Defensive XML fallback for a narrow test/runtime where an Office
        # library is intentionally omitted.  It remains bounded by the ZIP
        # checks above and never changes governance instructions.
        for name, data in selected:
            try:
                root = ElementTree.fromstring(data)
                for value in root.itertext():
                    value = re.sub(r"\s+", " ", value).strip()
                    if value:
                        collector.add(value)
                        collector.add(" ")
                        if collector.truncated:
                            break
            except ElementTree.ParseError:
                # A malformed optional member should not be presented as an
                # empty document; retain a stable preparation failure.
                raise DocumentPreparationError("document_invalid") from None
            if collector.truncated:
                break
        return collector.result()
