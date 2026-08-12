from datetime import datetime, timedelta, timezone

from prompt_toolkit.utils import get_cwidth

from fleetops.application.services.interaction_service import (
    InteractionKind, InteractionRequest, InteractionStatus,
)
from fleetops.console.renderers import render_entry, render_interaction, render_welcome
from fleetops.console.view_model import ScrollbackEntry, ScrollbackEntryKind


def _interaction() -> InteractionRequest:
    now = datetime.now(timezone.utc)
    return InteractionRequest(
        interaction_id="interaction-1", interaction_version="interaction-v1",
        kind=InteractionKind.APPROVAL, status=InteractionStatus.PENDING,
        session_id="session-1", root_user_message_id="root-1",
        source_run_id="run-1", source_call_id="call-1",
        prepared_action_id="action-1", prepared_action_hash="a" * 64,
        requested_actor_id="operator", response_schema={"type": "object"},
        safe_payload={"preview": {"summary": "Update one file"}},
        created_at=now, expires_at=now + timedelta(minutes=10), decided_at=None,
        decided_by=None, response=None, record_revision=1,
    )


def test_welcome_is_responsive_and_never_overflows():
    for width in (50, 64, 80, 120):
        rendered = render_welcome(
            workspace="D:/work", model="model", environment="demo",
            mode="approval_required", width=width,
        )
        assert all(get_cwidth(line) <= width for line in rendered.splitlines())


def test_interaction_renders_exact_action_without_exposing_ids_by_default():
    request = _interaction()
    rendered = render_interaction(request)
    assert "Update one file" in rendered
    assert request.interaction_id not in rendered
    assert request.interaction_id in render_interaction(request, details=True)


def test_assistant_message_is_not_truncated():
    content = "line\n" * 250 + "final-tail"
    rendered = render_entry(ScrollbackEntry(
        "assistant", ScrollbackEntryKind.ASSISTANT, content,
    ))
    assert "final-tail" in rendered
