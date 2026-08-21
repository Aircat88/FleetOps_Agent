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


def session_payload(metadata: SessionMetadata) -> dict[str, Any]:
    value = metadata.model_dump(mode="json")
    value.pop("actor_id", None)
    return value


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
        "session": session_payload(result.metadata),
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
