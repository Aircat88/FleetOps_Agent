from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from fleetops.config.application import AttachmentSettings
from fleetops.infrastructure.attachments.service import AttachmentError, AttachmentService
from fleetops.infrastructure.session.sqlite import SQLiteSessionStore
from fleetops.bootstrap.application import build_fleetops_application
from fleetops.config.application import FleetOpsSettings
from fleetops.llm.types import ModelCapabilities
from fleetops.testing.fake_llm import FakeLLM
from fleetops.webui.app import create_webui_app
from fleetops.webui.event_hub import SessionEventHub


class Upload:
    def __init__(self, content: bytes) -> None:
        self.content = content
        self.offset = 0

    async def read(self, size: int) -> bytes:
        chunk = self.content[self.offset : self.offset + size]
        self.offset += len(chunk)
        await asyncio.sleep(0)
        return chunk


@pytest.mark.asyncio
async def test_streamed_upload_is_managed_and_idempotent(tmp_path: Path) -> None:
    store = SQLiteSessionStore(tmp_path / "sessions.sqlite3")
    await store.initialize()
    service = AttachmentService(
        tmp_path / "attachments",
        store,
        AttachmentSettings(max_file_bytes=64, max_total_bytes=128, _env_file=None),
    )
    ref = await service.stage_upload(
        Upload(b"hello world"), actor_id="actor", draft_id="draft_1234",
        source="browser_dev", declared_media_type="text/plain", filename="report.txt",
        idempotency_key="upload-1234",
    )
    assert ref.attachment_id.startswith("att_")
    assert ref.sha256_prefix == "b94d27b9934d"
    assert not any(service.tmp_root.glob("*.part"))
    retry = await service.stage_upload(
        Upload(b"hello world"), actor_id="actor", draft_id="draft_1234",
        source="browser_dev", declared_media_type="text/plain", filename="report.txt",
        idempotency_key="upload-1234",
    )
    assert retry == ref
    with pytest.raises(AttachmentError) as conflict:
        await service.stage_upload(
            Upload(b"different"), actor_id="actor", draft_id="draft_1234",
            source="browser_dev", declared_media_type="text/plain", filename="report.txt",
            idempotency_key="upload-1234",
        )
    assert conflict.value.code == "idempotency_conflict"
    assert "storage_key" not in ref.to_payload()


@pytest.mark.asyncio
async def test_mime_and_size_rejections_leave_no_part(tmp_path: Path) -> None:
    store = SQLiteSessionStore(tmp_path / "sessions.sqlite3")
    await store.initialize()
    service = AttachmentService(
        tmp_path / "attachments",
        store,
        AttachmentSettings(max_file_bytes=4, _env_file=None),
    )
    with pytest.raises(AttachmentError) as too_large:
        await service.stage_upload(
            Upload(b"12345"), actor_id="actor", draft_id="draft_1234",
            source="browser_dev", declared_media_type="text/plain", filename="a.txt",
            idempotency_key="upload-5678",
        )
    assert too_large.value.code == "file_too_large"
    assert not any(service.tmp_root.glob("*.part"))


@pytest.mark.asyncio
async def test_content_dedup_keeps_blob_until_last_owner_releases(tmp_path: Path) -> None:
    store = SQLiteSessionStore(tmp_path / "sessions.sqlite3")
    await store.initialize()
    service = AttachmentService(tmp_path / "attachments", store)
    kwargs = {
        "source": "browser_dev", "declared_media_type": "text/plain",
        "filename": "same.txt",
    }
    first = await service.stage_upload(
        Upload(b"shared"), actor_id="actor-a", draft_id="draft_shared_a",
        idempotency_key="upload-shared-a", **kwargs,
    )
    second = await service.stage_upload(
        Upload(b"shared"), actor_id="actor-b", draft_id="draft_shared_b",
        idempotency_key="upload-shared-b", **kwargs,
    )
    assert first.sha256_prefix == second.sha256_prefix
    record = await store.get_attachment(first.attachment_id)
    assert record is not None
    managed = service.root / record.storage_key
    await service.release(first.attachment_id, actor_id="actor-a")
    assert managed.exists()
    await service.release(second.attachment_id, actor_id="actor-b")
    assert not managed.exists()


def test_http_ingress_returns_safe_ref_and_preview(tmp_path: Path) -> None:
    settings = FleetOpsSettings(
        workspace_root=tmp_path / "workspace",
        app_data_root=tmp_path / "app-data",
        session_db_path=tmp_path / "sessions.sqlite3",
        artifact_root=tmp_path / "artifacts",
        credential_store_path=tmp_path / "credentials.json",
        audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl",
        trace_enabled=False,
        _env_file=None,
    )
    application = build_fleetops_application(
        FakeLLM((), model_id="fake-model", capabilities=ModelCapabilities(True, False, True, 128_000)),
        application_settings=settings,
        product_event_sink=SessionEventHub(),
    )
    app = create_webui_app(application, event_hub=SessionEventHub())
    with TestClient(app) as client:
        bootstrap = client.get("/webui/bootstrap").json()
        headers = {
            "Authorization": f"Bearer {bootstrap['token']}",
            "Idempotency-Key": "upload-http-1",
        }
        response = client.post(
            "/api/attachments/staged",
            headers=headers,
            data={"draft_id": "draft_http1", "source": "browser_dev"},
            files={"file": ("note.txt", b"hello from http", "text/plain")},
        )
        assert response.status_code == 201, response.text
        payload = response.json()
        assert payload["attachment_id"].startswith("att_")
        assert "storage_key" not in payload
        assert "path" not in payload
        preview = client.get(
            f"/api/attachments/{payload['attachment_id']}/preview", headers=headers
        )
        assert preview.status_code == 200
        assert preview.content == b"hello from http"
        assert preview.headers["x-content-type-options"] == "nosniff"


def test_message_claims_attachment_atomically(tmp_path: Path) -> None:
    settings = FleetOpsSettings(
        workspace_root=tmp_path / "workspace", app_data_root=tmp_path / "app-data",
        session_db_path=tmp_path / "sessions.sqlite3", artifact_root=tmp_path / "artifacts",
        credential_store_path=tmp_path / "credentials.json", audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl", trace_enabled=False, _env_file=None,
    )
    application = build_fleetops_application(
        FakeLLM((), model_id="fake-model", capabilities=ModelCapabilities(True, False, True, 128_000)),
        application_settings=settings, product_event_sink=SessionEventHub(),
    )
    hub = SessionEventHub()
    app = create_webui_app(application, event_hub=hub)
    with TestClient(app) as client:
        bootstrap = client.get("/webui/bootstrap").json()
        auth = {"Authorization": f"Bearer {bootstrap['token']}"}
        uploaded = client.post(
            "/api/attachments/staged", headers={**auth, "Idempotency-Key": "upload-claim-1"},
            data={"draft_id": "draft_claim1", "source": "browser_dev"},
            files={"file": ("note.txt", b"claim me", "text/plain")},
        ).json()
        project = client.post(
            "/api/projects",
            headers=auth,
            json={
                "display_name": "Attachment project",
                "workspace_root": str(application.default_workspace_root),
            },
        )
        assert project.status_code == 201
        with client.websocket_connect(f"{bootstrap['ws_path']}?token={bootstrap['token']}") as socket:
            socket.send_json({"type": "new_chat", "project_id": project.json()["project_id"]})
            session = socket.receive_json()["session"]
            socket.send_json({
                "type": "message", "session_id": session["session_id"],
                "text": "", "revision": session["revision"],
                "attachment_ids": [uploaded["attachment_id"]],
            })
            for _ in range(100):
                frame = socket.receive_json()
                if frame["type"] == "turn_end":
                    break
        with __import__("sqlite3").connect(settings.session_db_path) as connection:
            state = connection.execute(
                "SELECT state, session_id FROM attachments WHERE attachment_id=?",
                (uploaded["attachment_id"],),
            ).fetchone()
            links = connection.execute(
                "SELECT COUNT(*) FROM message_attachments WHERE attachment_id=?",
                (uploaded["attachment_id"],),
            ).fetchone()[0]
        assert state[0] == "claimed"
        assert state[1] == session["session_id"]
        assert links == 1
        history = client.get(
            f"/api/sessions/{session['session_id']}/webui-thread", headers=auth
        ).json()
        user_entry = next(item for item in history["messages"] if item["kind"] == "user")
        assert user_entry["attachments"][0]["attachment_id"] == uploaded["attachment_id"]
