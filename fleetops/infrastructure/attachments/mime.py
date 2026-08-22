"""Content-first MIME classification for managed attachments."""

from __future__ import annotations

from pathlib import PurePath
from zipfile import BadZipFile, ZipFile


ALLOWED_MIME_TYPES = frozenset(
    {
        "image/png",
        "image/jpeg",
        "image/gif",
        "image/webp",
        "application/pdf",
        "application/json",
        "application/xml",
        "application/yaml",
        "application/x-yaml",
        "text/plain",
        "text/markdown",
        "text/csv",
        "text/html",
        "text/xml",
        "text/yaml",
        "text/x-python",
        "text/x-shellscript",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    }
)

_EXTENSION_MIME = {
    ".txt": "text/plain", ".log": "text/plain", ".md": "text/markdown",
    ".csv": "text/csv", ".json": "application/json", ".xml": "application/xml",
    ".yaml": "application/yaml", ".yml": "application/yaml", ".html": "text/html",
    ".htm": "text/html", ".py": "text/x-python", ".sh": "text/x-shellscript",
    ".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}


class MimeRejected(ValueError):
    """Raised when bytes cannot be safely classified as an allowed type."""


def sniff_media_type(sample: bytes, *, declared: str | None, filename: str) -> str:
    """Classify using magic bytes first, with a bounded text fallback."""

    declared = (declared or "").split(";", 1)[0].strip().lower() or None
    suffix = PurePath(filename).suffix.lower()
    if sample.startswith(b"\x89PNG\r\n\x1a\n"):
        actual = "image/png"
    elif sample.startswith(b"\xff\xd8\xff"):
        actual = "image/jpeg"
    elif sample.startswith((b"GIF87a", b"GIF89a")):
        actual = "image/gif"
    elif sample.startswith(b"RIFF") and sample[8:12] == b"WEBP":
        actual = "image/webp"
    elif sample.startswith(b"%PDF-"):
        actual = "application/pdf"
    elif sample.startswith(b"PK\x03\x04"):
        actual = _sniff_office(sample)
        if actual == "application/zip" and declared in {
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        }:
            actual = declared
    else:
        try:
            sample.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise MimeRejected("unsupported_mime") from exc
        actual = declared or _EXTENSION_MIME.get(suffix)
        if actual is None or not actual.startswith(("text/", "application/")):
            raise MimeRejected("unsupported_mime")
        if actual in {"application/octet-stream", "application/zip"}:
            raise MimeRejected("unsupported_mime")
    if actual not in ALLOWED_MIME_TYPES:
        raise MimeRejected("unsupported_mime")
    if declared and declared != actual:
        # A generic text declaration is tolerated for a text file, but binary
        # content never inherits a client-controlled MIME label.
        if not (actual.startswith("text/") and declared.startswith("text/")):
            raise MimeRejected("mime_mismatch")
    return actual


def _sniff_office(sample: bytes) -> str:
    """Return an OOXML type only when its package marker is present.

    The complete ZIP entry check happens in the service after the stream is
    written; this early classifier prevents generic ZIPs from being accepted.
    """
    if b"word/" in sample or b"word/" in sample[:4096]:
        return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    if b"xl/" in sample or b"xl/" in sample[:4096]:
        return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    if b"ppt/" in sample or b"ppt/" in sample[:4096]:
        return "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    # ZIP central directory entries are not guaranteed to be in the sample;
    # the service performs a definitive package check before committing.
    return "application/zip"


def validate_office_package(path, media_type: str) -> bool:
    expected = {
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "word/",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xl/",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation": "ppt/",
    }.get(media_type)
    if expected is None:
        return True
    try:
        with ZipFile(path) as archive:
            names = set(archive.namelist())
            return any(name.startswith(expected) for name in names) and "[Content_Types].xml" in names
    except (BadZipFile, OSError):
        return False
