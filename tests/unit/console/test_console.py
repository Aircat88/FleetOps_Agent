from __future__ import annotations

from datetime import datetime, timedelta, timezone
from io import StringIO

from fleetops.application.services.interaction_service import (
    InteractionKind, InteractionRequest, InteractionStatus,
)
from fleetops.console.cli import PROGRAM_NAME, _parser
from fleetops.console.display import ConsoleIO
from fleetops.console.view_model import InteractionRequested


def _request() -> InteractionRequest:
    now = datetime.now(timezone.utc)
    return InteractionRequest(
        interaction_id="interaction-1", interaction_version="interaction-v1",
        kind=InteractionKind.USER_INPUT, status=InteractionStatus.PENDING,
        session_id="session-1", root_user_message_id="root-1",
        source_run_id="run-1", source_call_id="call-1",
        prepared_action_id=None, prepared_action_hash=None,
        requested_actor_id="operator", response_schema={"type": "object"},
        safe_payload={"prompt": "Which service?"}, created_at=now,
        expires_at=now + timedelta(minutes=10), decided_at=None, decided_by=None,
        response=None, record_revision=1,
    )


def test_console_has_one_formal_parser_without_legacy_subcommands():
    parser = _parser()
    assert parser.prog == PROGRAM_NAME
    parsed = parser.parse_args(["--environment", "demo", "doctor", "--online"])
    assert parsed.command == "doctor"
    assert parsed.online is True


def test_console_projects_one_interaction_decision_state():
    stream = StringIO()
    io = ConsoleIO(stream)
    state = io.dispatch(InteractionRequested(_request()))
    assert state.decision is not None
    assert state.decision.kind.value == "interaction"
    assert "Which service?" in stream.getvalue()
