from __future__ import annotations

from datetime import datetime, timezone
import asyncio
import json

import pytest

from fleetops.agent_runtime.events import RuntimeEvent, RuntimeEventType
from fleetops.application.ports.audit import AuditEvent, AuditRecord
from fleetops.application.ports.evidence import (
    EvidenceMetadata,
    EvidenceTargetResult,
)
from fleetops.infrastructure.audit.jsonl import JsonlAuditPort
from fleetops.infrastructure.observability.event_sinks import JsonlEventSink
from fleetops.infrastructure.persistence.file_evidence import FileEvidencePort


@pytest.mark.asyncio
async def test_file_evidence_is_content_addressed_and_hash_verified(tmp_path):
    port = FileEvidencePort(tmp_path / "evidence")
    reference = await port.save_tool_output(
        "run-1",
        "linux_test",
        ("app-01",),
        {"secret": "[REDACTED]"},
        "safe output",
        (EvidenceTargetResult(target_id="app-01", status="success", data={"ok": True}),),
        EvidenceMetadata(
            collected_at=datetime.now(timezone.utc),
            content_type="application/json",
            truncated=False,
        ),
    )
    envelope = await port.load(reference)
    assert envelope["data"] == {"secret": "[REDACTED]"}
    assert len(envelope["content_hash"]) == 64
    assert "safe output" in json.dumps(envelope)


@pytest.mark.asyncio
async def test_file_evidence_serializes_concurrent_writes(tmp_path):
    port = FileEvidencePort(tmp_path / "evidence")
    metadata = EvidenceMetadata(
        collected_at=datetime.now(timezone.utc),
        content_type="application/json",
        truncated=False,
    )
    references = await asyncio.gather(
        *(
            port.save_tool_output(
                "run-concurrent",
                f"linux_tool-{index}",
                ("app-01",),
                {"index": index},
                None,
                (
                    EvidenceTargetResult(
                        target_id="app-01",
                        status="success",
                        data={"index": index},
                    ),
                ),
                metadata,
            )
            for index in range(20)
        )
    )
    assert len(set(references)) == 20
    assert len(list((tmp_path / "evidence" / "run-concurrent").glob("*.json"))) == 20


@pytest.mark.asyncio
async def test_audit_and_trace_use_independent_files(tmp_path):
    audit_path = tmp_path / "audit" / "audit.jsonl"
    trace_path = tmp_path / "trace" / "trace.jsonl"
    audit = JsonlAuditPort(audit_path)
    await audit.append(
        AuditRecord(
            event=AuditEvent.PROPOSED,
            occurred_at=datetime.now(timezone.utc),
            run_id="run-1",
            call_id="call-1",
            actor_id="actor",
            environment_id="demo",
            tool_name="linux_test",
            target_ids=("app-01",),
            arguments_digest="a" * 64,
        )
    )
    trace = JsonlEventSink(trace_path)
    await trace.emit(
        RuntimeEvent(
            RuntimeEventType.RUN_STARTED,
            "run-1",
            1,
            datetime.now(timezone.utc),
            {},
        )
    )
    assert '"event":"proposed"' in audit_path.read_text(encoding="utf-8")
    assert '"type": "run_started"' in trace_path.read_text(encoding="utf-8")
    assert audit_path != trace_path
