from __future__ import annotations

from datetime import datetime, timedelta, timezone
from io import StringIO
import json
from types import SimpleNamespace

from fleetops.application.services.interaction_service import (
    InteractionKind, InteractionRequest, InteractionStatus,
)
from fleetops.console.cli import PROGRAM_NAME, _ObservedModelRegistry, _parser
from fleetops.console.display import ConsoleIO
from fleetops.console.transcript import SessionTranscript
from fleetops.console.view_model import InteractionDecided, InteractionRequested
from fleetops.security.redaction import SecretRedactor
from fleetops.testing.fake_llm import FakeLLM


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


def test_console_observed_registry_tracks_the_latest_model_snapshot() -> None:
    first = FakeLLM([], model_id="profile-one")
    second = FakeLLM([], model_id="profile-two")
    registry = SimpleNamespace(
        snapshot=SimpleNamespace(revision=1, clients={"profile-one": first}),
        default_profile_id="profile-one",
        profiles=(),
        is_routable_chat_profile=lambda profile_id: profile_id == "profile-one",
    )
    trace = SimpleNamespace()
    observed = _ObservedModelRegistry(registry, trace)

    assert observed["profile-one"].model_id == "profile-one"
    registry.snapshot = SimpleNamespace(revision=2, clients={"profile-two": second})

    assert observed["profile-two"].model_id == "profile-two"


def test_console_projects_one_interaction_decision_state():
    stream = StringIO()
    io = ConsoleIO(stream)
    state = io.dispatch(InteractionRequested(_request()))
    assert state.decision is not None
    assert state.decision.kind.value == "interaction"
    assert "Which service?" in stream.getvalue()


def test_console_ui_action_transcript_includes_decision_status_generically(tmp_path):
    transcript = SessionTranscript(
        tmp_path,
        environment_id="demo",
        debug=False,
        redactor=SecretRedactor(),
    )
    io = ConsoleIO(StringIO(), transcript=transcript)

    io.dispatch(InteractionDecided("approved_once"))
    io.dispatch(InteractionDecided("xxxxx"))
    transcript.finish("completed")

    records = [
        json.loads(line)
        for line in transcript.path.read_text(encoding="utf-8").splitlines()
    ]
    decided = [
        record["data"]
        for record in records
        if record.get("event") == "console_ui_action"
        and record.get("data", {}).get("action") == "InteractionDecided"
    ]
    assert decided == [
        {"action": "InteractionDecided", "status": "approved_once"},
        {"action": "InteractionDecided", "status": "xxxxx"},
    ]
