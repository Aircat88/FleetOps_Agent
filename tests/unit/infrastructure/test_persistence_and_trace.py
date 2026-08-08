from __future__ import annotations

from datetime import datetime, timezone
import asyncio
import json

import pytest

from fleetops.agent_runtime.events import RuntimeEvent, RuntimeEventType
from fleetops.application.ports.audit import AuditEvent, AuditRecord
from fleetops.application.ports.artifact import RedactionClass
from fleetops.infrastructure.audit.jsonl import JsonlAuditPort
from fleetops.infrastructure.observability.event_sinks import JsonlEventSink
from fleetops.infrastructure.persistence.file_artifact import FileArtifactStore


@pytest.mark.asyncio
async def test_file_artifact_is_content_addressed_and_hash_verified(tmp_path):
    port = FileArtifactStore(tmp_path / "artifacts")
    content = json.dumps({"secret": "[REDACTED]", "output": "safe"}).encode()
    metadata = await port.write(
        content,
        session_id="session-1",
        run_id="run-1",
        tool_call_part_id="part-1",
        media_type="application/json",
        redaction_class=RedactionClass.SANITIZED,
    )
    assert await port.read(metadata.artifact_id) == content
    assert len(metadata.sha256) == 64
    assert metadata.byte_count == len(content)


@pytest.mark.asyncio
async def test_file_artifact_serializes_concurrent_writes(tmp_path):
    port = FileArtifactStore(tmp_path / "artifacts")
    artifacts = await asyncio.gather(
        *(
            port.write(
                str(index).encode(),
                session_id="session-concurrent",
                run_id="run-concurrent",
                tool_call_part_id=f"part-{index}",
                media_type="text/plain",
            )
            for index in range(20)
        )
    )
    assert len({item.artifact_id for item in artifacts}) == 20
    assert len(await port.list_session("session-concurrent")) == 20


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
