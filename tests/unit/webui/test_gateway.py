from __future__ import annotations

import json
import asyncio
import time
from io import BytesIO
import sqlite3
import zipfile
from datetime import datetime, timedelta, timezone

import pytest

from starlette.testclient import TestClient

from fleetops.bootstrap.application import build_fleetops_application
from fleetops.config.application import FleetOpsSettings
from fleetops.config.llm import LLMProfile
from fleetops.llm.types import (
    FinishReason,
    LLMRequest,
    LLMResponse,
    LLMRole,
    LLMToolCall,
    ModelCapabilities,
    TokenUsage,
)
from fleetops.testing.fake_llm import FakeLLM, response_events
from tests.fixtures.projects import create_project
from fleetops.webui.app import create_webui_app
from fleetops.webui.auth import WebUITokenManager
from fleetops.webui.event_hub import SessionEventHub


def _settings(tmp_path) -> FleetOpsSettings:
    return FleetOpsSettings(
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


def _completion(answer: str, *, emit_text: bool = True) -> LLMResponse:
    return LLMResponse(
        text=answer if emit_text else None,
        tool_calls=(
            LLMToolCall(
                id="complete-1",
                name="fleetops_submit_completion",
                arguments_json=json.dumps({"outcome": "success", "answer": answer}),
            ),
        ),
        usage=TokenUsage(input_tokens=4, output_tokens=3),
        finish_reason=FinishReason.TOOL_CALLS,
        model="fake-model",
        latency_ms=1,
    )


def _tool_call(call_id: str, name: str, arguments: dict[str, object]) -> LLMToolCall:
    return LLMToolCall(
        id=call_id,
        name=name,
        arguments_json=json.dumps(arguments),
    )


class _ToolThenCompletionLLM:
    """Emits one governed Tool call, then resolves the follow-up to completion."""

    model_id = "fake-model"
    capabilities = ModelCapabilities(True, False, True, 128_000)

    def __init__(self, call: LLMToolCall, answer: str) -> None:
        self.call = call
        self.answer = answer
        self.requests: list[LLMRequest] = []

    async def stream(self, request: LLMRequest):
        self.requests.append(request)
        if len(self.requests) == 1:
            current = LLMResponse(
                text=None,
                tool_calls=(self.call,),
                usage=TokenUsage(input_tokens=4, output_tokens=2),
                finish_reason=FinishReason.TOOL_CALLS,
                model=self.model_id,
                latency_ms=1,
            )
        else:
            tool_message = next(
                item for item in reversed(request.messages)
                if item.role is LLMRole.TOOL
            )
            payload = json.loads(tool_message.content or "{}")
            completion: dict[str, object]
            if payload.get("status") == "success":
                governance = (payload.get("data") or {}).get("_fleetops")
                completion = {
                    "outcome": "success",
                    "answer": self.answer,
                }
                if isinstance(governance, dict) and governance.get("prepared_action_id"):
                    completion["claimed_action_ids"] = [governance["prepared_action_id"]]
                if payload.get("evidence_refs"):
                    completion["evidence_refs"] = payload["evidence_refs"]
            else:
                completion = {
                    "outcome": "blocked",
                    "answer": "The requested action was not approved.",
                }
            current = LLMResponse(
                text=self.answer,
                tool_calls=(
                    _tool_call(
                        f"complete-{len(self.requests)}",
                        "fleetops_submit_completion",
                        completion,
                    ),
                ),
                usage=TokenUsage(input_tokens=4, output_tokens=3),
                finish_reason=FinishReason.TOOL_CALLS,
                model=self.model_id,
                latency_ms=1,
            )
        for event in response_events(current):
            yield event


def _approval_llm() -> _ToolThenCompletionLLM:
    return _ToolThenCompletionLLM(
        _tool_call(
            "create-approved",
            "create_file",
            {"path": "approved.txt", "content": "approved\n", "overwrite": False},
        ),
        "created",
    )


def _user_input_llm() -> _ToolThenCompletionLLM:
    return _ToolThenCompletionLLM(
        _tool_call(
            "ask-user",
            "fleetops_request_user_input",
            {"question": "Which environment should FleetOps inspect?"},
        ),
        "thank you",
    )


def _collect_frames(socket, predicate, limit: int = 200) -> tuple[dict[str, object], ...]:
    frames: list[dict[str, object]] = []
    for _ in range(limit):
        frame = socket.receive_json()
        assert frame["type"] != "error", frame
        frames.append(frame)
        if predicate(frame):
            return tuple(frames)
    raise AssertionError("WebSocket frame predicate was not satisfied")


def _create_project(client: TestClient, token: str, name: str = "Test project") -> str:
    response = client.post(
        "/api/projects",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "display_name": name,
            "workspace_root": str(client.app.state.gateway.application.default_workspace_root),
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["project_id"]


def test_project_delete_removes_local_sessions_without_touching_workspace_files(tmp_path) -> None:
    hub = SessionEventHub()
    application = build_fleetops_application(
        FakeLLM(()), application_settings=_settings(tmp_path), product_event_sink=hub,
    )
    app = create_webui_app(application, event_hub=hub)
    with TestClient(app) as client:
        bootstrap = client.get("/webui/bootstrap").json()
        headers = {"Authorization": f"Bearer {bootstrap['token']}"}
        project_id = _create_project(client, bootstrap["token"])
        project = next(item for item in client.get("/api/projects", headers=headers).json()["projects"] if item["project_id"] == project_id)
        marker = application.default_workspace_root / "keep-me.txt"
        marker.write_text("source data", encoding="utf-8")
        created = client.post(
            f"/api/projects/{project_id}/sessions", headers=headers,
            json={"mode": "approval_required"},
        )
        assert created.status_code == 201, created.text

        deleted = client.request(
            "DELETE", f"/api/projects/{project_id}", headers=headers,
            json={"expected_revision": project["revision"]},
        )
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["deleted_session_count"] == 1
        assert client.get("/api/projects", headers=headers).json() == {"projects": []}
        assert client.get("/api/sessions", headers=headers).json() == {"sessions": []}
        assert marker.read_text(encoding="utf-8") == "source data"


@pytest.mark.asyncio
async def test_application_events_reach_session_hub(tmp_path) -> None:
    hub = SessionEventHub()
    application = build_fleetops_application(
        FakeLLM((_completion("ready"),), model_id="fake-model", capabilities=ModelCapabilities(True, False, True, 128_000)),
        application_settings=_settings(tmp_path),
        product_event_sink=hub,
    )
    await application.start()
    try:
        project = await create_project(application, actor_id="fleetops-webui")
        metadata = await application.sessions.create_session(
            environment_id="demo", actor_id="fleetops-webui", project_id=project.project_id,
        )
        subscription = hub.subscribe(metadata.session_id)
        task = asyncio.create_task(application.sessions.submit_message(session_id=metadata.session_id, user_input="hello", actor_id="fleetops-webui", expected_revision=metadata.revision))
        event = await asyncio.wait_for(subscription.queue.get(), timeout=2)
        assert event.session_id == metadata.session_id
        await task
        remaining = []
        while not subscription.queue.empty():
            remaining.append(subscription.queue.get_nowait().event_type)
        assert "text_delta" in [event.event_type, *remaining]
        subscription.close()
    finally:
        await application.close()


def test_bootstrap_auth_websocket_message_and_history_recovery(tmp_path) -> None:
    hub = SessionEventHub()
    application = build_fleetops_application(
        FakeLLM(
            (_completion("FleetOps is ready.", emit_text=False),),
            model_id="fake-model",
            capabilities=ModelCapabilities(True, False, True, 128_000),
        ),
        application_settings=_settings(tmp_path),
        product_event_sink=hub,
    )
    app = create_webui_app(application, event_hub=hub)

    with TestClient(app) as client:
        assert client.get("/health").json()["status"] == "ok"
        assert client.get("/api/sessions").status_code == 401
        bootstrap = client.get(
            "/webui/bootstrap", headers={"Origin": "http://127.0.0.1:5173"}
        ).json()
        assert bootstrap["capabilities"] == {
            "attachments": False,
            "model_selection": False,
            "voice_transcription": False,
            "file_preview": False,
            "fork": False,
            "slash_commands": True,
            "guidance_queue": False,
                "workspace": True,
                "server_scope": True,
                "approval": True,
            "user_input": True,
        }
        headers = {"Authorization": f"Bearer {bootstrap['token']}"}
        assert client.get("/api/sessions", headers=headers).json() == {"sessions": []}
        project_id = _create_project(client, bootstrap["token"])

        with client.websocket_connect(f"{bootstrap['ws_path']}?token={bootstrap['token']}") as socket:
            socket.send_json({"type": "new_chat", "project_id": project_id})
            attached = socket.receive_json()
            assert attached["type"] == "attached"
            session = attached["session"]
            assert hub.subscriber_count(session["session_id"]) == 1
            socket.send_json(
                {
                    "type": "message",
                    "session_id": session["session_id"],
                    "text": "hello",
                    "revision": session["revision"],
                }
            )
            frames = []
            while not any(item["type"] == "turn_end" for item in frames):
                frame = socket.receive_json()
                assert frame["type"] != "error", frame
                frames.append(frame)
            assert any(
                item["type"] == "delta" and item.get("text") == "FleetOps is ready."
                for item in frames
            )

        thread = client.get(
            f"/api/sessions/{session['session_id']}/webui-thread", headers=headers
        ).json()
        assert [item["kind"] for item in thread["messages"]] == [
            "user", "assistant", "run_status"
        ]
        assert thread["messages"][-1]["run_status"] == "completed"
        assert next(
            item["content"] for item in reversed(thread["messages"])
            if item["kind"] == "assistant"
        ) == "FleetOps is ready."
        listed = client.get("/api/sessions", headers=headers).json()["sessions"]
        assert listed[0]["title"] == "hello"
        assert listed[0]["preview"] == "FleetOps is ready."
        info = client.get(
            f"/api/sessions/{session['session_id']}/info", headers=headers
        ).json()
        assert info["run_count"] == 1
        assert info["latest_run"]["status"] == "completed"
        assert info["session"]["model_id"] == "fake-model"


def test_websocket_session_model_profile_can_change_while_idle(tmp_path) -> None:
    hub = SessionEventHub()
    capabilities = ModelCapabilities(True, False, True, 128_000)
    primary = FakeLLM((), model_id="model-a", capabilities=capabilities)
    secondary = FakeLLM((), model_id="model-b", capabilities=capabilities)
    application = build_fleetops_application(
        primary,
        llm_clients={"model-a": primary, "model-b": secondary},
        model_profiles=(
            LLMProfile("model-a", "model-a", "provider-a", "Provider A", "Model A", True),
            LLMProfile("model-b", "model-b", "provider-b", "Provider B", "Model B", False),
        ),
        application_settings=_settings(tmp_path),
        product_event_sink=hub,
    )
    app = create_webui_app(application, event_hub=hub)

    with TestClient(app) as client:
        bootstrap = client.get("/webui/bootstrap").json()
        assert bootstrap["capabilities"]["model_selection"] is True
        assert [item["provider_id"] for item in bootstrap["model_profiles"]] == [
            "provider-a", "provider-b"
        ]
        project_id = _create_project(client, bootstrap["token"])
        with client.websocket_connect(
            f"{bootstrap['ws_path']}?token={bootstrap['token']}"
        ) as socket:
            socket.send_json({"type": "new_chat", "project_id": project_id, "model_id": "model-b"})
            attached = socket.receive_json()
            assert attached["session"]["model_id"] == "model-b"
            socket.send_json({
                "type": "set_model",
                "session_id": attached["session"]["session_id"],
                "revision": attached["session"]["revision"],
                "model_id": "model-a",
            })
            updated = socket.receive_json()
            assert updated["type"] == "session_updated"
            assert updated["session"]["model_id"] == "model-a"


def test_websocket_expired_history_reactivates_when_model_changes_before_message(tmp_path) -> None:
    hub = SessionEventHub()
    capabilities = ModelCapabilities(True, False, True, 128_000)
    primary = FakeLLM((), model_id="model-a", capabilities=capabilities)
    secondary = FakeLLM(
        (_completion("continued with model b"),),
        model_id="model-b",
        capabilities=capabilities,
    )
    settings = _settings(tmp_path)
    application = build_fleetops_application(
        primary,
        llm_clients={"model-a": primary, "model-b": secondary},
        model_profiles=(
            LLMProfile("model-a", "model-a", "provider-a", "Provider A", "Model A", True),
            LLMProfile("model-b", "model-b", "provider-b", "Provider B", "Model B", False),
        ),
        application_settings=settings,
        product_event_sink=hub,
    )
    app = create_webui_app(application, event_hub=hub)

    with TestClient(app) as client:
        bootstrap = client.get("/webui/bootstrap").json()
        project_id = _create_project(client, bootstrap["token"])
        with client.websocket_connect(
            f"{bootstrap['ws_path']}?token={bootstrap['token']}"
        ) as socket:
            socket.send_json({"type": "new_chat", "project_id": project_id})
            session = socket.receive_json()["session"]

        with sqlite3.connect(settings.session_db_path) as connection:
            connection.execute(
                """UPDATE sessions SET status='expired', revision=revision+1
                WHERE session_id=?""",
                (session["session_id"],),
            )

        with client.websocket_connect(
            f"{bootstrap['ws_path']}?token={bootstrap['token']}"
        ) as socket:
            socket.send_json({"type": "attach", "session_id": session["session_id"]})
            attached = socket.receive_json()
            assert attached["session"]["status"] == "expired"
            socket.send_json({
                "type": "set_model",
                "session_id": session["session_id"],
                "revision": attached["session"]["revision"],
                "model_id": "model-b",
            })
            updated = socket.receive_json()
            assert updated["type"] == "session_updated"
            assert updated["session"]["status"] == "open"
            assert updated["session"]["model_id"] == "model-b"
            socket.send_json({
                "type": "message",
                "session_id": session["session_id"],
                "revision": updated["session"]["revision"],
                "text": "continue this history",
            })
            frames = _collect_frames(socket, lambda frame: frame["type"] == "turn_end")

    assert frames[-1]["status"] == "completed"
    with sqlite3.connect(settings.session_db_path) as connection:
        run = connection.execute(
            "SELECT model_id FROM runs WHERE session_id=? ORDER BY started_at DESC LIMIT 1",
            (session["session_id"],),
        ).fetchone()
    assert run == ("model-b",)


def test_closed_session_is_omitted_from_session_list(tmp_path) -> None:
    hub = SessionEventHub()
    application = build_fleetops_application(
        FakeLLM(()), application_settings=_settings(tmp_path), product_event_sink=hub
    )
    app = create_webui_app(application, event_hub=hub)

    with TestClient(app) as client:
        bootstrap = client.get("/webui/bootstrap").json()
        headers = {"Authorization": f"Bearer {bootstrap['token']}"}
        project_id = _create_project(client, bootstrap["token"])
        with client.websocket_connect(
            f"{bootstrap['ws_path']}?token={bootstrap['token']}"
        ) as socket:
            socket.send_json({"type": "new_chat", "project_id": project_id})
            session = socket.receive_json()["session"]

        closed = client.post(
            f"/api/sessions/{session['session_id']}/delete",
            headers=headers,
            json={"revision": session["revision"]},
        )
        assert closed.status_code == 200
        listed = client.get("/api/sessions", headers=headers)
        assert listed.status_code == 200
        assert listed.json() == {"sessions": []}


def test_foreign_origin_and_oversized_frame_are_rejected(tmp_path) -> None:
    hub = SessionEventHub()
    application = build_fleetops_application(
        FakeLLM(()), application_settings=_settings(tmp_path), product_event_sink=hub
    )
    app = create_webui_app(application, event_hub=hub)
    with TestClient(app) as client:
        assert client.get(
            "/webui/bootstrap", headers={"Origin": "https://example.com"}
        ).status_code == 403
        token = client.get("/webui/bootstrap").json()["token"]
        with client.websocket_connect(f"/webui/ws?token={token}") as socket:
            socket.send_text("x" * (128 * 1024 + 1))
            assert socket.receive_json()["error"]["code"] == "frame_too_large"


def test_expired_websocket_token_preflight_and_static_path_safety(tmp_path) -> None:
    now = datetime(2026, 8, 20, tzinfo=timezone.utc)
    tokens = WebUITokenManager(
        ttl=timedelta(seconds=1),
        clock=lambda: now,
    )
    static_dir = tmp_path / "dist"
    static_dir.mkdir()
    (static_dir / "index.html").write_text("<h1>FleetOps</h1>", encoding="utf-8")
    secret = tmp_path / "secret.txt"
    secret.write_text("must-not-leak", encoding="utf-8")
    hub = SessionEventHub()
    application = build_fleetops_application(
        FakeLLM(()), application_settings=_settings(tmp_path), product_event_sink=hub
    )
    app = create_webui_app(
        application,
        event_hub=hub,
        token_manager=tokens,
        static_dir=static_dir,
    )

    with TestClient(app) as client:
        bootstrap = client.get("/webui/bootstrap").json()
        now += timedelta(seconds=2)
        with pytest.raises(Exception):
            with client.websocket_connect(f"/webui/ws?token={bootstrap['token']}"):
                pass

        response = client.options(
            "/api/sessions",
            headers={"Origin": "http://127.0.0.1:5173"},
        )
        assert response.status_code == 204
        assert response.headers["access-control-allow-origin"] == "http://127.0.0.1:5173"

        traversal = client.get("/%2e%2e/secret.txt")
        assert traversal.status_code == 404
        assert "must-not-leak" not in traversal.text


def test_websocket_commands_require_an_attached_session(tmp_path) -> None:
    hub = SessionEventHub()
    application = build_fleetops_application(
        FakeLLM(()), application_settings=_settings(tmp_path), product_event_sink=hub
    )
    app = create_webui_app(application, event_hub=hub)

    with TestClient(app) as client:
        token = client.get("/webui/bootstrap").json()["token"]
        with client.websocket_connect(f"/webui/ws?token={token}") as socket:
            socket.send_json({"type": "stop", "session_id": "not-attached"})
            assert socket.receive_json()["error"]["code"] == "invalid_frame"
            socket.send_json(
                {
                    "type": "set_session_controls",
                    "session_id": "not-attached",
                    "revision": 1,
                    "mode": "full_auto",
                }
            )
            assert socket.receive_json()["error"]["code"] == "invalid_frame"


def test_websocket_stop_cancels_an_active_run(tmp_path) -> None:
    gate = asyncio.Event()
    hub = SessionEventHub()
    application = build_fleetops_application(
        FakeLLM(
            (_completion("later"),),
            model_id="fake-model",
            capabilities=ModelCapabilities(True, False, True, 128_000),
            gate=gate,
        ),
        application_settings=_settings(tmp_path),
        product_event_sink=hub,
    )
    app = create_webui_app(application, event_hub=hub)

    with TestClient(app) as client:
        bootstrap = client.get("/webui/bootstrap").json()
        project_id = _create_project(client, bootstrap["token"])
        with client.websocket_connect(f"{bootstrap['ws_path']}?token={bootstrap['token']}") as socket:
            socket.send_json({"type": "new_chat", "project_id": project_id})
            session = socket.receive_json()["session"]
            socket.send_json(
                {
                    "type": "message",
                    "session_id": session["session_id"],
                    "text": "wait",
                    "revision": session["revision"],
                }
            )
            # Let submit_message register its active Run before the stop frame.
            time.sleep(0.2)
            socket.send_json({"type": "stop", "session_id": session["session_id"]})
            _collect_frames(
                socket, lambda frame: frame["type"] == "cancel_requested"
            )
            gate.set()
            _collect_frames(
                socket,
                lambda frame: frame["type"] == "turn_end"
                and frame.get("status") == "cancelled",
            )


def test_websocket_approval_uses_prepared_action_and_resumes(tmp_path) -> None:
    hub = SessionEventHub()
    application = build_fleetops_application(
        _approval_llm(),
        application_settings=_settings(tmp_path),
        product_event_sink=hub,
    )
    app = create_webui_app(application, event_hub=hub)

    with TestClient(app) as client:
        bootstrap = client.get("/webui/bootstrap").json()
        headers = {"Authorization": f"Bearer {bootstrap['token']}"}
        project_id = _create_project(client, bootstrap["token"])
        with client.websocket_connect(f"{bootstrap['ws_path']}?token={bootstrap['token']}") as socket:
            socket.send_json({"type": "new_chat", "project_id": project_id})
            attached = socket.receive_json()
            session = attached["session"]
            socket.send_json(
                {
                    "type": "message",
                    "session_id": session["session_id"],
                    "text": "create approved.txt",
                    "revision": session["revision"],
                }
            )
            approval_frames = _collect_frames(
                socket,
                lambda frame: frame["type"] == "fleetops_approval",
            )
            approval = next(
                frame
                for frame in approval_frames
                if frame["type"] == "fleetops_approval"
            )
            interaction = approval["interaction"]
            socket.send_json(
                {
                    "type": "interaction_response",
                    "session_id": session["session_id"],
                    "revision": approval["session"]["revision"],
                    "interaction_id": interaction["interaction_id"],
                    "interaction_revision": interaction["record_revision"],
                    "prepared_action_hash": interaction["prepared_action_hash"],
                    "response": {"decision": "approve_once"},
                }
            )
            _collect_frames(
                socket,
                lambda frame: frame["type"] == "turn_end"
                and frame.get("status") in {"completed", "partial"},
            )

        thread = client.get(
            f"/api/sessions/{session['session_id']}/webui-thread", headers=headers
        ).json()
        assert any(item["kind"] == "tool" and item["tool_status"] == "succeeded" for item in thread["messages"])
        assert next(
            item["content"] for item in reversed(thread["messages"])
            if item["kind"] == "assistant" and item["content"]
        ) == "created"
        approval_history = next(
            item for item in thread["messages"] if item["kind"] == "interaction"
        )
        assert approval_history["interaction"]["status"] == "approved"
        assert approval_history["interaction"]["response"] == {"decision": "approve_once"}
        prepared = approval_history["interaction"]["prepared_action"]
        assert prepared["risk"] == "medium"
        assert prepared["preview"]["summary"]
        completed_tool = next(item for item in thread["messages"] if item["kind"] == "tool")
        assert completed_tool["tool_summary"]["arguments"]["path"] == "approved.txt"
        assert completed_tool["tool_summary"]["changes"]
        assert completed_tool["tool_summary"]["artifacts"]
        artifact_url = completed_tool["tool_summary"]["artifacts"][0]["url"]
        artifact_response = client.get(artifact_url, headers=headers)
        assert artifact_response.status_code == 200
        assert artifact_response.headers["x-content-type-options"] == "nosniff"
        assert "storage_key" not in completed_tool["tool_summary"]["artifacts"][0]


def test_websocket_user_input_resumes_and_session_controls_update(tmp_path) -> None:
    hub = SessionEventHub()
    application = build_fleetops_application(
        _user_input_llm(),
        application_settings=_settings(tmp_path),
        product_event_sink=hub,
    )
    app = create_webui_app(application, event_hub=hub)
    with TestClient(app) as client:
        bootstrap = client.get("/webui/bootstrap").json()
        headers = {"Authorization": f"Bearer {bootstrap['token']}"}
        project_id = _create_project(client, bootstrap["token"])
        with client.websocket_connect(f"{bootstrap['ws_path']}?token={bootstrap['token']}") as socket:
            socket.send_json({"type": "new_chat", "project_id": project_id})
            attached = socket.receive_json()
            session = attached["session"]
            socket.send_json(
                {
                    "type": "message",
                    "session_id": session["session_id"],
                    "text": "ask me",
                    "revision": session["revision"],
                }
            )
            input_frames = _collect_frames(
                socket,
                lambda frame: frame["type"] == "fleetops_input",
            )
            input_frame = next(
                frame
                for frame in input_frames
                if frame["type"] == "fleetops_input"
            )
            interaction = input_frame["interaction"]
            socket.send_json(
                {
                    "type": "interaction_response",
                    "session_id": session["session_id"],
                    "revision": input_frame["session"]["revision"],
                    "interaction_id": interaction["interaction_id"],
                    "interaction_revision": interaction["record_revision"],
                    "response": {"answer": "staging"},
                }
            )
            reply_frames = _collect_frames(
                socket,
                lambda frame: frame["type"] == "turn_end"
                and frame.get("status") in {"completed", "partial"},
            )
            latest_session = next(
                (
                    frame["session"]
                    for frame in reversed(reply_frames)
                    if frame["type"] == "session_updated"
                ),
                session,
            )

            socket.send_json(
                {
                    "type": "set_session_controls",
                    "session_id": session["session_id"],
                    "revision": latest_session["revision"],
                    "mode": "full_auto",
                }
            )
            updated = _collect_frames(
                socket, lambda frame: frame["type"] == "session_updated"
            )[-1]
            assert updated["session"]["mode"] == "full_auto"
            assert updated["session"]["workspace_root"] == session["workspace_root"]

        thread = client.get(
            f"/api/sessions/{session['session_id']}/webui-thread", headers=headers
        ).json()
        assert next(
            item["content"] for item in reversed(thread["messages"])
            if item["kind"] == "assistant" and item["content"]
        ) == "thank you"
        input_history = next(
            item for item in thread["messages"] if item["kind"] == "interaction"
        )
        assert input_history["interaction"]["status"] == "answered"
        assert input_history["interaction"]["response"] == {"answer": "staging"}


def test_websocket_manual_compaction_reports_when_history_is_too_short(tmp_path) -> None:
    hub = SessionEventHub()
    application = build_fleetops_application(
        FakeLLM(
            (), capabilities=ModelCapabilities(True, False, True, 128_000)
        ),
        application_settings=_settings(tmp_path),
        product_event_sink=hub,
    )
    app = create_webui_app(application, event_hub=hub)

    with TestClient(app) as client:
        bootstrap = client.get("/webui/bootstrap").json()
        project_id = _create_project(client, bootstrap["token"])
        with client.websocket_connect(
            f"{bootstrap['ws_path']}?token={bootstrap['token']}"
        ) as socket:
            socket.send_json({"type": "new_chat", "project_id": project_id})
            attached = socket.receive_json()
            session = attached["session"]
            socket.send_json({
                "type": "compact",
                "session_id": session["session_id"],
                "revision": session["revision"],
            })
            frames = _collect_frames(
                socket, lambda frame: frame["type"] == "turn_end"
            )

    compact_result = next(frame for frame in frames if frame["type"] == "command_result")
    assert compact_result["command"] == "/compact"
    assert compact_result["compacted"] is False


def test_memory_session_and_project_switches_are_persisted(tmp_path) -> None:
    hub = SessionEventHub()
    application = build_fleetops_application(
        FakeLLM(()), application_settings=_settings(tmp_path), product_event_sink=hub,
    )
    app = create_webui_app(application, event_hub=hub)

    with TestClient(app) as client:
        bootstrap = client.get("/webui/bootstrap").json()
        headers = {"Authorization": f"Bearer {bootstrap['token']}"}
        project_id = _create_project(client, bootstrap["token"])
        initial = client.get(
            f"/api/memory-settings?project_id={project_id}", headers=headers,
        )
        assert initial.status_code == 200
        assert initial.json() == {"enabled": True, "revision": 0}
        disabled = client.put(
            f"/api/memory-settings?project_id={project_id}", headers={**headers, "Idempotency-Key": "settings-1"},
            json={"enabled": False, "expected_revision": 0},
        )
        assert disabled.status_code == 200
        assert disabled.json() == {"enabled": False, "revision": 1}
        replayed = client.put(
            f"/api/memory-settings?project_id={project_id}", headers={**headers, "Idempotency-Key": "settings-1"},
            json={"enabled": True, "expected_revision": 1},
        )
        assert replayed.status_code == 200
        assert replayed.json() == {"enabled": False, "revision": 1}
        assert client.put(
            f"/api/memory-settings?project_id={project_id}", headers={**headers, "Idempotency-Key": "settings-2"},
            json={"enabled": True, "expected_revision": 0},
        ).status_code == 409

        with client.websocket_connect(
            f"{bootstrap['ws_path']}?token={bootstrap['token']}"
        ) as socket:
            socket.send_json({"type": "new_chat", "project_id": project_id})
            session = socket.receive_json()["session"]
            socket.send_json({
                "type": "message", "session_id": session["session_id"],
                "text": "/memory off", "revision": session["revision"],
            })
            frames = _collect_frames(socket, lambda frame: frame["type"] == "turn_end")

    updated = next(frame for frame in frames if frame["type"] == "session_updated")
    assert updated["session"]["disabled_plugin_ids"] == ["memory"]
    result = next(frame for frame in frames if frame["type"] == "command_result")
    assert result["command"] == "/memory"
    assert result["enabled"] is False


def test_memory_review_history_is_available_after_the_request_returns(tmp_path) -> None:
    hub = SessionEventHub()
    application = build_fleetops_application(
        FakeLLM(()), application_settings=_settings(tmp_path), product_event_sink=hub,
    )
    app = create_webui_app(application, event_hub=hub)

    with TestClient(app) as client:
        bootstrap = client.get("/webui/bootstrap").json()
        headers = {
            "Authorization": f"Bearer {bootstrap['token']}",
            "Idempotency-Key": "review-request-1",
        }
        project_id = _create_project(client, bootstrap["token"])
        created = client.post(
            f"/api/projects/{project_id}/sessions",
            headers=headers, json={"mode": "approval_required"},
        )
        assert created.status_code == 201, created.text
        session_id = created.json()["session_id"]

        requested = client.post(
            f"/api/memory-reviews?project_id={project_id}&session_id={session_id}",
            headers=headers, json={"focus": "review current session"},
        )
        assert requested.status_code == 202, requested.text
        job_id = requested.json()["job"]["job_id"]

        history = client.get(
            f"/api/memory-reviews?project_id={project_id}&session_id={session_id}",
            headers={"Authorization": f"Bearer {bootstrap['token']}"},
        )
        assert history.status_code == 200, history.text
        assert any(item["job_id"] == job_id for item in history.json()["jobs"])


def test_memory_mutations_are_replayable_as_durable_thread_activity(tmp_path) -> None:
    hub = SessionEventHub()
    application = build_fleetops_application(
        FakeLLM(()), application_settings=_settings(tmp_path), product_event_sink=hub,
    )
    app = create_webui_app(application, event_hub=hub)

    with TestClient(app) as client:
        bootstrap = client.get("/webui/bootstrap").json()
        headers = {"Authorization": f"Bearer {bootstrap['token']}", "Idempotency-Key": "activity-1"}
        project_id = _create_project(client, bootstrap["token"])
        created = client.post(
            f"/api/projects/{project_id}/sessions", headers=headers,
            json={"mode": "approval_required"},
        )
        session_id = created.json()["session_id"]
        imported = client.post(
            f"/api/memories/import?project_id={project_id}&session_id={session_id}",
            headers={**headers, "Idempotency-Key": "activity-import"},
            json={"records": [{
                "memory_id": "imported-queue", "active_revision_id": "imported-rev-1",
                "kind": "project_context", "title": "Queue policy",
                "content": "Use the durable queue.", "scope": "project",
                "sources": [{"source_kind": "session_message", "citation": "source-1"}],
            }]},
        )
        assert imported.status_code == 201, imported.text
        candidate = imported.json()["candidates"][0]
        confirmed = client.post(
            f"/api/memory-candidates/{candidate['candidate_id']}/confirm?project_id={project_id}&session_id={session_id}",
            headers={**headers, "Idempotency-Key": "activity-confirm"},
            json={
                "expected_revision": candidate["revision"],
                "content_hash": candidate["content_hash"], "scope_kind": "project",
            },
        )
        assert confirmed.status_code == 201, confirmed.text
        activity = client.get(
            f"/api/memory-activity?project_id={project_id}&session_id={session_id}",
            headers={"Authorization": f"Bearer {bootstrap['token']}"},
        )

    assert [(item["kind"], item["title"]) for item in activity.json()["activities"]] == [
        ("candidate_proposed", "Queue policy"),
        ("candidate_confirmed", "Queue policy"),
    ]


def test_memory_overview_and_private_candidate_mutation_need_no_open_project(tmp_path) -> None:
    hub = SessionEventHub()
    application = build_fleetops_application(
        FakeLLM(()), application_settings=_settings(tmp_path), product_event_sink=hub,
    )
    app = create_webui_app(application, event_hub=hub)

    with TestClient(app) as client:
        bootstrap = client.get("/webui/bootstrap").json()
        headers = {"Authorization": f"Bearer {bootstrap['token']}"}
        project_id = _create_project(client, bootstrap["token"])
        created = client.post(
            f"/api/projects/{project_id}/sessions", headers={**headers, "Idempotency-Key": "overview-session"},
            json={"mode": "approval_required"},
        )
        assert created.status_code == 201, created.text
        session_id = created.json()["session_id"]
        imported = client.post(
            f"/api/memories/import?project_id={project_id}&session_id={session_id}",
            headers={**headers, "Idempotency-Key": "overview-import"},
            json={"records": [{
                "memory_id": "private-overview", "active_revision_id": "private-overview-rev",
                "kind": "user_preference", "title": "称呼", "content": "称呼用户为李瑞",
                "scope": "actor_private",
                "sources": [{"source_kind": "session_message", "citation": "source-1"}],
            }]},
        )
        assert imported.status_code == 201, imported.text
        candidate = imported.json()["candidates"][0]

        overview = client.get("/api/memory-overview", headers=headers)
        assert overview.status_code == 200, overview.text
        assert overview.json()["memories"] == []
        assert overview.json()["candidates"][0]["candidate_id"] == candidate["candidate_id"]
        assert overview.json()["candidates"][0]["scope"] == "actor_private"

        confirmed = client.post(
            f"/api/memory-candidates/{candidate['candidate_id']}/confirm",
            headers={**headers, "Idempotency-Key": "overview-confirm"},
            json={
                "expected_revision": candidate["revision"],
                "content_hash": candidate["content_hash"],
                "scope_kind": "actor_private",
            },
        )
        assert confirmed.status_code == 201, confirmed.text

        refreshed = client.get("/api/memory-overview", headers=headers)

    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["candidates"][0]["status"] == "confirmed"
    assert refreshed.json()["memories"][0]["scope"] == "actor_private"


def test_rest_schema_and_unknown_api_are_safe(tmp_path) -> None:
    hub = SessionEventHub()
    application = build_fleetops_application(
        FakeLLM(()),
        application_settings=_settings(tmp_path),
        product_event_sink=hub,
    )
    app = create_webui_app(application, event_hub=hub)

    with TestClient(app) as client:
        bootstrap = client.get("/webui/bootstrap").json()
        headers = {"Authorization": f"Bearer {bootstrap['token']}"}
        assert client.get("/api/workspaces", headers=headers).json()["controls"]["mode"] is True
        settings = client.get("/api/settings", headers=headers).json()
        assert settings["local_only"] is True
        assert settings["persistence"] == "sqlite"
        commands = client.get("/api/commands", headers=headers).json()["commands"]
        assert [item["command"] for item in commands] == [
            "/new", "/stop", "/compact", "/remember", "/memory", "/model", "/skill",
        ]
        assert [item["lifecycle"] for item in commands] == [
            "finalize_active_turn",
            "stop_active_turn",
            "side_channel",
            "side_channel",
            "side_channel",
            "side_channel",
            "side_channel",
        ]
        assert client.get("/api/usage", headers=headers).json()["supported"] is False
        assert client.get("/api/settings/skills", headers=headers).json()["supported"] is False
        assert client.get("/api/sessions/does-not-exist", headers=headers).json()["supported"] is False


def test_skill_routes_use_preview_confirm_and_enablement_facts(tmp_path) -> None:
    hub = SessionEventHub()
    application = build_fleetops_application(
        FakeLLM(()), application_settings=_settings(tmp_path), product_event_sink=hub
    )
    app = create_webui_app(application, event_hub=hub)
    archive = BytesIO()
    with zipfile.ZipFile(archive, "w") as source:
        source.writestr("demo/SKILL.md", "---\nname: Demo Skill\ndescription: Safe demo\n---\n# Demo\n")

    with TestClient(app) as client:
        bootstrap = client.get("/webui/bootstrap").json()
        headers = {
            "Authorization": f"Bearer {bootstrap['token']}",
            "Content-Type": "application/zip",
            "X-Skill-Filename": "demo.zip",
        }
        preview = client.post("/api/skills/imports", content=archive.getvalue(), headers=headers)
        assert preview.status_code == 201
        payload = preview.json()
        assert payload["preview"]["display_name"] == "Demo Skill"
        assert client.get("/api/skills", headers={"Authorization": headers["Authorization"]}).json()["skills"] == []

        installed = client.post(
            f"/api/skills/imports/{payload['import_id']}/confirm",
            headers={"Authorization": headers["Authorization"]},
        )
        assert installed.status_code == 200
        skill = installed.json()
        project_id = _create_project(client, bootstrap["token"])
        enabled = client.post(
            f"/api/skills/{skill['skill_id']}/enablement",
            headers={"Authorization": headers["Authorization"]},
            json={
                "global_enablement": {"enabled": True, "revision": 0},
                "project_enablements": [
                    {"project_id": project_id, "enabled": True, "revision": 0},
                ],
            },
        )
        assert enabled.status_code == 200
        catalog = client.get("/api/skills", headers={"Authorization": headers["Authorization"]}).json()["skills"]
        assert catalog[0]["source_type"] == "local_zip_unverified"
        assert catalog[0]["effective_enabled"] is True

        detail = client.get(
            f"/api/skills/{skill['skill_id']}", headers={"Authorization": headers["Authorization"]}
        ).json()
        project_enabled = client.post(
            f"/api/skills/{skill['skill_id']}/enablement",
            headers={"Authorization": headers["Authorization"]},
            json={
                "global_enablement": {"enabled": True, "revision": 1},
                "project_enablements": [
                    {"project_id": project_id, "enabled": False, "revision": 1},
                ],
            },
        )
        assert project_enabled.status_code == 200
        project_catalog = client.get(
            f"/api/skills?project_id={project_id}", headers={"Authorization": headers["Authorization"]}
        ).json()["skills"]
        assert project_catalog[0]["effective_enabled"] is False
        assert project_catalog[0]["effective_scope_kind"] == "project"

        blocked_delete = client.post(
            f"/api/skills/{skill['skill_id']}/delete",
            headers={"Authorization": headers["Authorization"]},
            json={"expected_revision": skill["revision"]},
        )
        assert blocked_delete.status_code == 409
        assert blocked_delete.json()["error"]["code"] == "skill_enabled"

        global_disabled = client.post(
            f"/api/skills/{skill['skill_id']}/enablement",
            headers={"Authorization": headers["Authorization"]},
            json={
                "global_enablement": {"enabled": False, "revision": 2},
                "project_enablements": [
                    {"project_id": project_id, "enabled": False, "revision": 2},
                ],
            },
        )
        assert global_disabled.status_code == 200
        deleted = client.post(
            f"/api/skills/{skill['skill_id']}/delete",
            headers={"Authorization": headers["Authorization"]},
            json={"expected_revision": skill["revision"]},
        )
        assert deleted.status_code == 200
        assert deleted.json()["retired"] is True
        assert client.get(
            "/api/skills", headers={"Authorization": headers["Authorization"]}
        ).json()["skills"] == []


def test_expired_session_remains_in_sidebar_and_reopens_safely_on_next_message(tmp_path) -> None:
    hub = SessionEventHub()
    settings = _settings(tmp_path)
    application = build_fleetops_application(
        FakeLLM(
            (_completion("continued safely"),),
            capabilities=ModelCapabilities(True, False, True, 128_000),
        ),
        application_settings=settings,
        product_event_sink=hub,
    )
    app = create_webui_app(application, event_hub=hub)

    with TestClient(app) as client:
        bootstrap = client.get("/webui/bootstrap").json()
        headers = {"Authorization": f"Bearer {bootstrap['token']}"}
        project_id = _create_project(client, bootstrap["token"])
        with client.websocket_connect(
            f"{bootstrap['ws_path']}?token={bootstrap['token']}"
        ) as socket:
            socket.send_json({"type": "new_chat", "project_id": project_id})
            source = socket.receive_json()["session"]

        with sqlite3.connect(settings.session_db_path) as connection:
            connection.execute(
                """UPDATE sessions SET status='expired', revision=revision+1
                WHERE session_id=?""",
                (source["session_id"],),
            )

        listed = client.get("/api/sessions", headers=headers).json()["sessions"]
        expired = next(item for item in listed if item["session_id"] == source["session_id"])
        assert expired["status"] == "expired"
        thread = client.get(
            f"/api/sessions/{source['session_id']}/webui-thread", headers=headers
        )
        assert thread.status_code == 200
        assert thread.json()["session"]["status"] == "expired"

        with client.websocket_connect(
            f"{bootstrap['ws_path']}?token={bootstrap['token']}"
        ) as socket:
            socket.send_json({"type": "attach", "session_id": source["session_id"]})
            attached = socket.receive_json()
            assert attached["session"]["status"] == "expired"
            socket.send_json({
                "type": "message",
                "session_id": source["session_id"],
                "text": "continue this history",
                "revision": thread.json()["session"]["revision"],
            })
            frames = _collect_frames(socket, lambda frame: frame["type"] == "turn_end")
        assert any(
            frame["type"] == "session_updated"
            and frame["session"]["status"] == "open"
            and frame["session"]["session_id"] == source["session_id"]
            for frame in frames
        )
        with sqlite3.connect(settings.session_db_path) as connection:
            current = connection.execute(
                "SELECT status, mode, scope_revision, config_revision FROM sessions WHERE session_id=?",
                (source["session_id"],),
            ).fetchone()
        assert current is not None
        assert current[0] == "open"
        assert current[1] == "approval_required"
        assert current[2] == 1
        assert current[3] == 1
