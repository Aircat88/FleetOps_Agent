from __future__ import annotations

from datetime import datetime, timezone

import pytest

from fleetops.agent_runtime.events import RuntimeEvent, RuntimeEventType
from fleetops.interfaces.events import (
    ActionProgress,
    ApprovalRequested,
    ProgressUpdated,
    RetryWaitStarted,
    RuntimeProductEventProjector,
    SessionStateChanged,
    TurnCompleted,
    UserInputRequested,
    ContextUsageUpdated,
    MemoryReviewCard,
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
                "interaction_id": "interaction-1",
                "prepared_action_id": "action-1",
                "prepared_action_hash": "a" * 64,
                "expires_at": "2026-07-24T00:10:00+00:00",
                "command": "must not appear in event",
            },
        )
    )
    await projector.emit(
        runtime_event(
            RuntimeEventType.ACTION_STEP_COMPLETED,
            6,
            {
                "prepared_action_id": "action-1",
                "batch_id": "canary",
                "step_id": "write-1",
                "target_id": "app-01",
                "stage": "write",
                "effect_status": "succeeded",
                "stdout": "secret output must not appear",
            },
        )
    )
    await projector.emit(runtime_event(RuntimeEventType.RUN_COMPLETED, 7))

    assert [type(event) for event in sink.events] == [
        SessionStateChanged,
        ProgressUpdated,
        RetryWaitStarted,
        UserInputRequested,
        ApprovalRequested,
        ActionProgress,
        TurnCompleted,
    ]
    assert [event.sequence for event in sink.events] == [1, 2, 3, 4, 5, 6, 7]
    assert all(event.session_id == "s-1" for event in sink.events)
    assert all(event.run_id == "run-1" for event in sink.events)
    serialized = str([event.to_dict() for event in sink.events])
    assert sink.events[5].to_dict()["type"] == "action_step_completed"
    assert sink.events[4].interaction_id == "interaction-1"
    assert sink.events[4].prepared_action_id == "action-1"
    assert "do not expose" not in serialized
    assert "secret-model" not in serialized
    assert "must not appear" not in serialized
    assert "secret output" not in serialized


@pytest.mark.asyncio
async def test_context_usage_projection_keeps_only_safe_counts():
    sink = MemoryProductSink()
    projector = RuntimeProductEventProjector("s-1", sink)
    await projector.emit(runtime_event(
        RuntimeEventType.CONTEXT_USAGE_UPDATED, 1,
        {
            "llm_call_index": 2, "estimated_input_tokens": 42000,
            "fixed_tokens": 5000, "history_tokens": 31000,
            "tool_schema_tokens": 6000, "usable_input_tokens": 120000,
            "context_window_tokens": 128000, "compaction_applied": True,
            "prompt": "must not be exposed",
        },
    ))

    event = sink.events[0]
    assert isinstance(event, ContextUsageUpdated)
    assert event.estimated_input_tokens == 42000
    assert event.compaction_applied is True
    assert "must not be exposed" not in str(event.to_dict())


@pytest.mark.asyncio
async def test_memory_review_projection_exposes_only_card_state():
    sink = MemoryProductSink()
    projector = RuntimeProductEventProjector("s-1", sink)
    await projector.emit(runtime_event(
        RuntimeEventType.MEMORY_REVIEW, 1,
        {"job_id": "review-1", "status": "completed", "candidate_count": 2, "prompt": "secret"},
    ))

    event = sink.events[0]
    assert isinstance(event, MemoryReviewCard)
    assert event.to_dict()["job_id"] == "review-1"
    assert "secret" not in str(event.to_dict())


@pytest.mark.parametrize(
    ("event_type", "status"),
    [
        (RuntimeEventType.DEADLINE_INSUFFICIENT, "deadline_insufficient"),
        (RuntimeEventType.MODEL_RETRY_EXHAUSTED, "model_retry_exhausted"),
        (RuntimeEventType.MODEL_REQUEST_REJECTED, "model_request_rejected"),
    ],
)
@pytest.mark.asyncio
async def test_expected_runtime_stop_projects_to_terminal_product_event(
    event_type, status
):
    sink = MemoryProductSink()
    projector = RuntimeProductEventProjector("s-1", sink)

    await projector.emit(runtime_event(event_type, 1))

    assert isinstance(sink.events[0], TurnCompleted)
    assert sink.events[0].status == status
