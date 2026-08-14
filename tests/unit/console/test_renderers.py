from datetime import datetime, timedelta, timezone

from prompt_toolkit.utils import get_cwidth

from fleetops.application.services.interaction_service import (
    InteractionKind, InteractionRequest, InteractionStatus,
)
from fleetops.console.renderers import render_entry, render_interaction, render_welcome
from fleetops.console.presentation import (
    ConsolePresentationProjector,
    ToolPresentationState,
    safe_entry_details,
)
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
    assert request.prepared_action_hash not in render_interaction(request, details=True)


def test_entry_details_are_allowlisted_and_do_not_dump_nested_payloads():
    entry = ScrollbackEntry(
        "tool-1", ScrollbackEntryKind.TOOL, "updated", title="Edit file",
        details={
            "status": "succeeded",
            "path": "src/app.py",
            "lines_added": 3,
            "request": {"authorization": "Bearer secret"},
            "stdout": "private output",
            "prepared_action_hash": "a" * 64,
        },
    )
    rendered = safe_entry_details(entry)
    assert "Status" in rendered and "src/app.py" in rendered
    assert "secret" not in rendered
    assert "private output" not in rendered
    assert "a" * 64 not in rendered


def test_tool_projector_preserves_unknown_and_only_exposes_safe_details():
    projected = ConsolePresentationProjector.tool(
        call_id="call-1", tool_name="run_command", status="unknown",
        summary="Effect could not be confirmed",
        details={
            "target": "app-01",
            "effect_kind": "write",
            "artifact_ids": ["artifact-1"],
            "request": {"token": "secret"},
        },
    )
    assert projected.lifecycle is ToolPresentationState.UNKNOWN
    assert projected.target == "app-01"
    assert projected.artifact_refs == ("artifact-1",)
    assert all("secret" not in row.value for row in projected.detail_rows)

    rendered = render_entry(ScrollbackEntry(
        "tool-unknown", ScrollbackEntryKind.TOOL,
        "Effect could not be confirmed", title="run_command",
        details={"status": "unknown", "call_id": "call-1"},
    ))
    assert rendered.startswith("! ")


def test_assistant_message_is_not_truncated():
    content = "line\n" * 250 + "final-tail"
    rendered = render_entry(ScrollbackEntry(
        "assistant", ScrollbackEntryKind.ASSISTANT, content,
    ))
    assert "final-tail" in rendered


def test_turn_summary_is_honest_about_unreported_usage_and_duration():
    from fleetops.console.renderers import render_turn_summary

    rendered = render_turn_summary(
        agent="fleetops", model="test", duration_seconds=None,
        input_tokens=0, output_tokens=0, tools=2, usage_reported=False,
    )
    assert "duration unavailable" in rendered
    assert "usage not reported by provider" in rendered
    assert "unknown" not in rendered
