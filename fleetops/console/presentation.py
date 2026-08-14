"""Safe, typed presentation contracts for the retained Console surface."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from collections.abc import Mapping
from typing import Any, Literal

from fleetops.console.view_model import ScrollbackEntry


class ToolPresentationState(StrEnum):
    PREPARING = "preparing"
    AWAITING_APPROVAL = "awaiting_approval"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"
    DENIED = "denied"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class DetailRow:
    label: str
    value: str


@dataclass(frozen=True, slots=True)
class VerificationPresentation:
    status: Literal["passed", "failed", "not_applicable", "unknown"]
    summary: str


@dataclass(frozen=True, slots=True)
class ToolPresentation:
    call_id: str
    tool_name: str
    lifecycle: ToolPresentationState
    label: str
    target: str | None
    summary: str
    started_at: datetime | None = None
    completed_at: datetime | None = None
    duration_ms: int | None = None
    effect_kind: str | None = None
    verification: VerificationPresentation | None = None
    artifact_refs: tuple[str, ...] = ()
    detail_rows: tuple[DetailRow, ...] = ()


TOOL_MARKS = {
    ToolPresentationState.PREPARING: "…",
    ToolPresentationState.AWAITING_APPROVAL: "?",
    ToolPresentationState.RUNNING: "…",
    ToolPresentationState.SUCCEEDED: "✓",
    ToolPresentationState.PARTIAL: "△",
    ToolPresentationState.FAILED: "×",
    ToolPresentationState.DENIED: "−",
    ToolPresentationState.CANCELLED: "−",
    ToolPresentationState.UNKNOWN: "!",
}


def tool_lifecycle(status: str) -> ToolPresentationState:
    """Normalize persisted/runtime states without making a success assumption."""
    normalized = status.casefold().replace("-", "_")
    aliases = {
        "completed": ToolPresentationState.SUCCEEDED,
        "success": ToolPresentationState.SUCCEEDED,
        "succeeded": ToolPresentationState.SUCCEEDED,
        "partial": ToolPresentationState.PARTIAL,
        "failed": ToolPresentationState.FAILED,
        "denied": ToolPresentationState.DENIED,
        "rejected": ToolPresentationState.DENIED,
        "cancelled": ToolPresentationState.CANCELLED,
        "unknown": ToolPresentationState.UNKNOWN,
        "preparing": ToolPresentationState.PREPARING,
        "awaiting_approval": ToolPresentationState.AWAITING_APPROVAL,
        "awaiting_interaction": ToolPresentationState.AWAITING_APPROVAL,
        "running": ToolPresentationState.RUNNING,
    }
    return aliases.get(normalized, ToolPresentationState.UNKNOWN)


class ConsolePresentationProjector:
    """Build safe Tool presentation from already-redacted product facts."""

    @staticmethod
    def tool(
        *, call_id: str | None, tool_name: str, status: str,
        summary: str = "", details: Mapping[str, Any] | None = None,
    ) -> ToolPresentation:
        safe = details or {}
        rows = tuple(
            DetailRow(label, value)
            for key, label in _SAFE_DETAIL_FIELDS
            if (value := _safe_detail_value(safe.get(key))) is not None
        )
        artifacts = safe.get("artifact_ids", ())
        artifact_refs = tuple(
            str(item) for item in artifacts
            if isinstance(item, (str, int, float, bool))
        ) if isinstance(artifacts, (list, tuple, set, frozenset)) else ()
        verification_text = _safe_detail_value(safe.get("verification_summary"))
        lifecycle = tool_lifecycle(status)
        return ToolPresentation(
            call_id=call_id or "unknown",
            tool_name=tool_name,
            lifecycle=lifecycle,
            label=tool_name.replace("_", " ").strip().title() or "Tool",
            target=(
                _safe_detail_value(safe.get("target"))
                or _safe_detail_value(safe.get("path"))
            ),
            summary=summary[:500],
            effect_kind=_safe_detail_value(safe.get("effect_kind")),
            verification=(
                VerificationPresentation(
                    status="failed" if lifecycle is ToolPresentationState.FAILED else "unknown",
                    summary=verification_text,
                ) if verification_text else None
            ),
            artifact_refs=artifact_refs,
            detail_rows=rows,
        )


_SAFE_DETAIL_FIELDS = (
    ("status", "Status"),
    ("target", "Target"),
    ("path", "Path"),
    ("summary", "Summary"),
    ("lines_added", "Lines added"),
    ("lines_deleted", "Lines deleted"),
    ("exit_status", "Exit status"),
    ("exit_code", "Exit code"),
    ("effect_kind", "Effect"),
    ("artifact_id", "Artifact"),
    ("artifact_ids", "Artifacts"),
    ("verification_summary", "Verification"),
    ("code", "Error code"),
    ("message", "Message"),
    ("next_action", "Next action"),
)


def safe_entry_details(entry: ScrollbackEntry) -> str:
    """Project only explicitly approved, scalar presentation facts."""
    source: Mapping[str, Any] = entry.details
    rows: list[DetailRow] = []
    for key, label in _SAFE_DETAIL_FIELDS:
        value = source.get(key)
        rendered = _safe_detail_value(value)
        if rendered is not None:
            rows.append(DetailRow(label, rendered))
    if entry.title:
        rows.insert(0, DetailRow("Entry", entry.title))
    return "\n".join(f"{row.label:<14} {row.value}" for row in rows)


def _safe_detail_value(value: Any) -> str | None:
    if value is None or isinstance(value, (Mapping, bytes, bytearray)):
        return None
    if isinstance(value, (list, tuple, set, frozenset)):
        if not all(isinstance(item, (str, int, float, bool)) for item in value):
            return None
        return ", ".join(str(item) for item in value)
    if not isinstance(value, (str, int, float, bool)):
        return None
    rendered = str(value).replace("\r", " ").replace("\n", " ")
    return rendered[:500]
