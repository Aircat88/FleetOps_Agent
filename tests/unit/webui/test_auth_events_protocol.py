from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from fleetops.interfaces.events import TextDelta
from fleetops.webui.auth import WebUITokenManager, bearer_token, is_local_origin
from fleetops.webui.event_hub import SessionEventHub
from fleetops.webui.projections import event_payload
from fleetops.webui.ws_protocol import INBOUND_FRAME_ADAPTER


def test_short_lived_token_and_local_origin_policy() -> None:
    now = datetime(2026, 8, 20, tzinfo=timezone.utc)
    manager = WebUITokenManager(ttl=timedelta(seconds=30), clock=lambda: now)
    issued = manager.issue()

    assert manager.validate(issued.value)
    assert not manager.validate("wrong")
    assert bearer_token(f"Bearer {issued.value}") == issued.value
    assert is_local_origin("http://127.0.0.1:5173")
    assert is_local_origin("http://localhost:8765")
    assert not is_local_origin("https://example.com")

    now += timedelta(seconds=31)
    assert not manager.validate(issued.value)


@pytest.mark.asyncio
async def test_event_hub_isolates_sessions_and_drops_when_unsubscribed() -> None:
    hub = SessionEventHub(queue_size=1)
    first = hub.subscribe("s-one")
    second = hub.subscribe("s-two")
    event = TextDelta(
        session_id="s-one",
        run_id="r-one",
        sequence=1,
        occurred_at=datetime.now(timezone.utc),
        block_id="text-1",
        text="hello",
    )

    await hub.emit(event)

    assert await asyncio.wait_for(first.queue.get(), timeout=0.1) is event
    assert second.queue.empty()
    first.close()
    await hub.emit(event)
    assert hub.subscriber_count("s-one") == 0


def test_websocket_contract_and_event_projection_are_bounded() -> None:
    frame = INBOUND_FRAME_ADAPTER.validate_python(
        {"type": "message", "session_id": "s-one", "text": "hello", "revision": 2}
    )
    assert frame.type == "message"
    with pytest.raises(ValidationError):
        INBOUND_FRAME_ADAPTER.validate_python(
            {"type": "message", "session_id": "s-one", "text": "", "revision": 2}
        )
    with pytest.raises(ValidationError):
        INBOUND_FRAME_ADAPTER.validate_python(
            {"type": "attach", "session_id": "s-one", "unexpected": "secret"}
        )
    approval = INBOUND_FRAME_ADAPTER.validate_python(
        {
            "type": "interaction_response",
            "session_id": "s-one",
            "revision": 3,
            "interaction_id": "interaction-one",
            "interaction_revision": 1,
            "prepared_action_hash": "a" * 64,
            "response": {"decision": "approve_for_session"},
        }
    )
    assert approval.response == {"decision": "approve_for_session"}
    user_input = INBOUND_FRAME_ADAPTER.validate_python(
        {
            "type": "interaction_response",
            "session_id": "s-one",
            "revision": 4,
            "interaction_id": "interaction-two",
            "interaction_revision": 1,
            "response": {"answer": "continue"},
        }
    )
    assert user_input.response == {"answer": "continue"}
    controls = INBOUND_FRAME_ADAPTER.validate_python(
        {
            "type": "set_session_controls",
            "session_id": "s-one",
            "revision": 5,
            "mode": "full_auto",
        }
    )
    assert controls.mode == "full_auto"
    with pytest.raises(ValidationError):
        INBOUND_FRAME_ADAPTER.validate_python(
            {
                "type": "set_session_controls",
                "session_id": "s-one",
                "revision": 5,
                "workspace_root": "D:/workspace",
            }
        )
    with pytest.raises(ValidationError):
        INBOUND_FRAME_ADAPTER.validate_python(
            {
                "type": "set_session_controls",
                "session_id": "s-one",
                "revision": 5,
                "machine_scope": ["node-a"],
            }
        )

    payload = event_payload(
        TextDelta(
            session_id="s-one",
            run_id="r-one",
            sequence=1,
            occurred_at=datetime.now(timezone.utc),
            block_id="text-1",
            text="hello",
        )
    )
    assert payload["type"] == "delta"
    assert payload["session_id"] == "s-one"
    assert payload["text"] == "hello"
