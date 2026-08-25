from __future__ import annotations

from datetime import datetime, timezone

import pytest

from fleetops.application.services.memory_review_scheduler import ReviewJob, ReviewTrigger
from fleetops.infrastructure.memory.storage import MemoryStorage


@pytest.mark.asyncio
async def test_review_journal_recovers_prompt_audit_identity(tmp_path) -> None:
    storage = MemoryStorage(tmp_path / "memory")
    await storage.initialize()
    job = ReviewJob(
        "review-1", "session-1", "actor-1", "project-1", "environment-1",
        "D:/workspace", 1, ReviewTrigger.MANUAL, "message-1",
        created_at=datetime.now(timezone.utc), prompt_id="memory.review",
        prompt_runtime_version="1.0.0", prompt_runtime_sha256="a" * 64,
        started_at=datetime.now(timezone.utc), completed_at=datetime.now(timezone.utc),
        input_tokens=42, output_tokens=9, duration_ms=15, empty_reason="no_candidate",
    )

    await storage.review_journal.save(job)
    recovered = await storage.review_journal.recoverable()

    assert len(recovered) == 1
    assert recovered[0].prompt_id == "memory.review"
    assert recovered[0].prompt_runtime_version == "1.0.0"
    assert recovered[0].prompt_runtime_sha256 == "a" * 64
    assert recovered[0].input_tokens == 42
    assert recovered[0].output_tokens == 9
    assert recovered[0].duration_ms == 15
    assert recovered[0].empty_reason == "no_candidate"

    history = await storage.review_journal.list_jobs("session-1")
    assert [item.job_id for item in history] == ["review-1"]
