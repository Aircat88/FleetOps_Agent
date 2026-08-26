"""Encoding, hashing, and diff primitives shared by workspace adapters."""

from __future__ import annotations

import difflib
import hashlib

from fleetops.application.ports.workspace import FileChange


def decode_content(raw: bytes) -> tuple[str, str, bool]:
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8"), "utf-8", True
    if raw.startswith(b"\xff\xfe"):
        return raw[2:].decode("utf-16-le"), "utf-16-le", True
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be"), "utf-16-be", True
    return raw.decode("utf-8"), "utf-8", False


def encode_content(text: str, encoding: str, bom: bool) -> bytes:
    raw = text.encode(encoding)
    if not bom:
        return raw
    return {"utf-8": b"\xef\xbb\xbf", "utf-16-le": b"\xff\xfe", "utf-16-be": b"\xfe\xff"}[encoding] + raw


def detect_newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def file_change(path: str, before: bytes | None, after: bytes | None, *, binary: bool = False) -> FileChange:
    if binary:
        diff = f"Binary file {path} changed ({len(before or b'')} -> {len(after or b'')} bytes)"
    else:
        before_text = decode_content(before)[0] if before is not None else ""
        after_text = decode_content(after)[0] if after is not None else ""
        diff = "".join(difflib.unified_diff(
            before_text.splitlines(True), after_text.splitlines(True),
            fromfile=f"a/{path}", tofile=f"b/{path}",
        ))
    operation = "create" if before is None else ("delete" if after is None else "edit")
    return FileChange(
        path, operation, sha256(before) if before is not None else None,
        sha256(after) if after is not None else None, diff,
    )
