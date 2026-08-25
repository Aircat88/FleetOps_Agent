from __future__ import annotations

import json
import hashlib
from types import SimpleNamespace
from datetime import datetime, timezone

import pytest

from fleetops.context.rehydration import ContextRehydrator, SessionContextLedger
from fleetops.application.ports.artifact import ArtifactMetadata, RedactionClass


class _Store:
    async def list_messages(self, _session_id):
        return (
            SimpleNamespace(message_id="user-1", role="user", content="Keep deployment changes reversible."),
            SimpleNamespace(message_id="assistant-1", role="assistant", content="Acknowledged."),
        )

    async def list_runs(self, _session_id):
        return (SimpleNamespace(
            run_id="run-active", status="running",
            toolset_snapshot={"tools": [{"name": "search_memory"}], "plugins": ["memory"]},
            prompt_snapshot={"plugin_instructions": [{"id": "memory_policy", "text": "governed memory"}]},
        ),)

    async def list_tool_calls(self, _session_id):
        return (SimpleNamespace(
            part_id="part-1", tool_name="search_memory", status="awaiting_approval",
            source_call_id="call-1", approval_id="approval-1", artifact_ids=("artifact-1",),
            verification_fact_ids=("fact-1",),
        ),)

    async def list_interactions(self, _session_id):
        return (SimpleNamespace(interaction_id="approval-1", status="pending"),)

    async def list_verification_facts(self, _session_id):
        return (SimpleNamespace(model_dump_json=lambda: '{"fact_id":"fact-1"}'),)

    async def list_artifacts(self, _session_id):
        return (SimpleNamespace(
            artifact_id="artifact-1", sha256=hashlib.sha256(b"deployment result: ok").hexdigest(), tool_call_part_id="part-1",
        ),)

    async def get_latest_task_record(self, _session_id, _root_message_id):
        return SimpleNamespace(model_dump_json=lambda: '{"goal":"complete review"}')


class _Artifacts:
    def __init__(
        self, *, session_id: str = "session-1",
        redaction_class: RedactionClass = RedactionClass.SANITIZED,
        content: bytes = b"deployment result: ok",
    ) -> None:
        self._session_id = session_id
        self._redaction_class = redaction_class
        self._content = content

    async def metadata(self, artifact_id: str):
        return ArtifactMetadata(
            artifact_id=artifact_id, session_id=self._session_id, run_id="run-active",
            tool_call_part_id="part-1", media_type="text/plain", byte_count=22,
            line_count=1, sha256=hashlib.sha256(b"deployment result: ok").hexdigest(), storage_key="artifact", 
            redaction_class=self._redaction_class, created_at=datetime.now(timezone.utc),
        )

    async def read(self, _artifact_id: str) -> bytes:
        return self._content


@pytest.mark.asyncio
async def test_rehydration_snapshot_covers_run_approval_tool_plugin_plan_and_artifact_state() -> None:
    snapshot = await SessionContextLedger().snapshot(_Store(), "session-1")

    assert snapshot.root_user_message_ids == ("user-1",)
    assert snapshot.active_run_ids == ("run-active",)
    assert snapshot.pending_interaction_ids == ("approval-1",)
    assert '"approval_id":"approval-1"' in snapshot.key_tool_calls[0]
    assert json.loads(snapshot.plugin_snapshot) == ["memory"]
    assert json.loads(snapshot.tool_snapshot)["tools"][0]["name"] == "search_memory"
    assert json.loads(snapshot.current_plan)["goal"] == "complete review"
    assert json.loads(snapshot.artifact_versions[0])["sha256"] == hashlib.sha256(b"deployment result: ok").hexdigest()

    rendered = await ContextRehydrator(_Artifacts()).render(
        snapshot, store=_Store(), session_id="session-1",
    )
    assert "host_rehydrated_state" in rendered
    assert "artifact-1" in rendered
    assert "Keep deployment changes reversible." in rendered
    assert "deployment result: ok" in rendered
    assert "memory_policy" in rendered


@pytest.mark.asyncio
async def test_rehydration_never_exposes_foreign_sensitive_or_stale_artifacts() -> None:
    snapshot = await SessionContextLedger().snapshot(_Store(), "session-1")
    for artifacts, expected_status in (
        (_Artifacts(session_id="other-session"), "unavailable"),
        (_Artifacts(redaction_class=RedactionClass.SENSITIVE), "unavailable"),
        (_Artifacts(content=b"different result"), "stale"),
    ):
        rendered = await ContextRehydrator(artifacts).render(
            snapshot, store=_Store(), session_id="session-1",
        )
        payload = json.loads(rendered.split("\n", 2)[2].rsplit("\n", 1)[0])
        recovered = payload["authorized_material"]["recent_artifacts"]
        assert recovered == [{"artifact_id": "artifact-1", "status": expected_status}]
        assert "different result" not in rendered
