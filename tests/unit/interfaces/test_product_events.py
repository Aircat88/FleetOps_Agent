from __future__ import annotations

from datetime import datetime, timezone

import pytest

from fleetops.agent_runtime.events import RuntimeEvent, RuntimeEventType
from fleetops.interfaces.events import (
    ApprovalRequested,
    ProgressUpdated,
    RetryWaitStarted,
    RuntimeProductEventProjector,
    SessionStateChanged,
    TurnCompleted,
    UserInputRequested,
)


class MemoryProductSink:
    def __init__(self) -> None:
        self.events = []

    async def emit(self, event) -> None:
        self.events.append(event)


def runtime_event(event_type, sequence, payload=None):
    return RuntimeEvent(
        type=event_type,
        run_id="run-1",
        sequence=sequence,
        occurred_at=datetime(2026, 7, 24, tzinfo=timezone.utc),
        payload=payload or {},
    )


@pytest.mark.asyncio
async def test_runtime_projection_produces_typed_safe_correlated_events():
    sink = MemoryProductSink()
    projector = RuntimeProductEventProjector("s-1", sink)
    await projector.emit(runtime_event(RuntimeEventType.RUN_STARTED, 1))
    await projector.emit(
        runtime_event(
            RuntimeEventType.LLM_STARTED,
            2,
            {"model_id": "secret-model", "prompt": "do not expose"},
        )
    )
    await projector.emit(
        runtime_event(
            RuntimeEventType.LLM_RETRY_WAIT_STARTED,
            3,
            {"category": "rate_limit", "retry_number": 1, "delay_seconds": 2.0},
        )
    )
    await projector.emit(runtime_event(RuntimeEventType.USER_INPUT_REQUESTED, 4))
    await projector.emit(
        runtime_event(
            RuntimeEventType.APPROVAL_REQUESTED,
            5,
            {
                "plan_id": "plan-1",
                "action_plan_hash": "a" * 64,
                "expires_at": "2026-07-24T00:10:00+00:00",
                "command": "must not appear in event",
            },
        )
    )
    await projector.emit(runtime_event(RuntimeEventType.RUN_COMPLETED, 6))

    assert [type(event) for event in sink.events] == [
        SessionStateChanged,
        ProgressUpdated,
        RetryWaitStarted,
        UserInputRequested,
        ApprovalRequested,
        TurnCompleted,
    ]
    assert [event.sequence for event in sink.events] == [1, 2, 3, 4, 5, 6]
    assert all(event.session_id == "s-1" for event in sink.events)
    assert all(event.run_id == "run-1" for event in sink.events)
    serialized = str([event.to_dict() for event in sink.events])
    assert "do not expose" not in serialized
    assert "secret-model" not in serialized
    assert "must not appear" not in serialized
