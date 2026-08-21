"""Safe FleetOps facts projected into browser payloads."""

from __future__ import annotations

from typing import Any

from fleetops.agents.fleetops.session_schemas import (
    SessionMetadata,
    SessionReplayEntry,
    SessionResumeResult,
)
from fleetops.interfaces.events import ProductEvent

MAX_THREAD_MESSAGES = 500
SESSION_TITLE_CHARS = 80
SESSION_PREVIEW_CHARS = 160


def session_payload(metadata: SessionMetadata) -> dict[str, Any]:
    value = metadata.model_dump(mode="json")
    value.pop("actor_id", None)
    return value


def session_display_payload(result: SessionResumeResult) -> dict[str, Any]:
    """Project rebuildable list copy from the first meaningful replay entries."""
    value = session_payload(result.metadata)
    user_texts = [
        entry.content.strip()
        for entry in result.replay
        if entry.kind == "user" and entry.content and entry.content.strip()
    ]
    visible_texts = [
        entry.content.strip()
        for entry in result.replay
        if entry.kind in {"user", "assistant"} and entry.content and entry.content.strip()
    ]
    title_source = user_texts[0] if user_texts else (visible_texts[0] if visible_texts else "")
    preview_source = visible_texts[-1] if visible_texts else ""
    value["title"] = _compact_text(title_source, SESSION_TITLE_CHARS)
    value["preview"] = _compact_text(preview_source, SESSION_PREVIEW_CHARS)
    return value


def _compact_text(value: str, limit: int) -> str:
    compact = " ".join(value.split())
    if len(compact) <= limit:
        return compact
    return f"{compact[: limit - 1].rstrip()}..."


def replay_payload(entry: SessionReplayEntry) -> dict[str, Any]:
    return entry.model_dump(mode="json")


def thread_payload(
    result: SessionResumeResult,
    *,
    limit: int = MAX_THREAD_MESSAGES,
    before: int | None = None,
) -> dict[str, Any]:
    limit = min(max(limit, 1), MAX_THREAD_MESSAGES)
    messages = [replay_payload(item) for item in result.replay]
    if before is not None:
        messages = [item for item in messages if item["sequence"] < before]
    has_more_before = len(messages) > limit
    page = messages[-limit:] if messages else []
    return {
        "session": session_display_payload(result),
        "messages": page,
        "interaction": (
            result.interaction_request.model_dump(mode="json")
            if result.interaction_request is not None
            else None
        ),
        "page": {
            "has_more_before": has_more_before,
            "before_cursor": page[0]["sequence"] if page else None,
            "limit": limit,
        },
    }


def event_payload(event: ProductEvent) -> dict[str, Any]:
    data = event.to_dict()
    event_type = data.pop("type")
    frame_type = {
        "text_delta": "delta",
        "turn_completed": "turn_end",
        "approval_requested": "fleetops_approval",
        "user_input_requested": "fleetops_input",
    }.get(str(event_type), "activity")
    return {"type": frame_type, "event": event_type, **data}
