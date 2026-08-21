"""Controlled real-ASGI server used only by the Phase 7.1 browser E2E."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

import uvicorn

from fleetops.bootstrap.application import build_fleetops_application
from fleetops.config.application import FleetOpsSettings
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
from fleetops.webui.app import create_webui_app
from fleetops.webui.event_hub import SessionEventHub


class DisconnectableTestApp:
    """Adds one test-control endpoint without changing production routes."""

    def __init__(self, app) -> None:
        self.app = app
        self.websocket_senders: set[object] = set()

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "http" and scope["path"] == "/__test__/disconnect":
            await send({"type": "http.response.start", "status": 204, "headers": []})
            await send({"type": "http.response.body", "body": b""})
            for websocket_send in tuple(self.websocket_senders):
                await websocket_send(
                    {"type": "websocket.close", "code": 1012, "reason": "test restart"}
                )
            return
        if scope["type"] != "websocket":
            await self.app(scope, receive, send)
            return
        self.websocket_senders.add(send)
        try:
            await self.app(scope, receive, send)
        finally:
            self.websocket_senders.discard(send)


class BrowserScenarioFakeLLM(FakeLLM):
    """Prompt-routed FakeLLM that keeps browser scenarios independent."""

    def __init__(self) -> None:
        super().__init__(
            (),
            model_id="fake-model",
            capabilities=ModelCapabilities(True, False, True, None),
        )

    async def stream(self, request: LLMRequest):
        self.requests.append(request)
        prompt = next(
            (
                message.content or ""
                for message in reversed(request.messages)
                if message.role is LLMRole.USER
            ),
            "",
        )
        lowered = prompt.lower()
        if "slow cancellation" in lowered:
            await asyncio.sleep(30)
        if "background session a" in lowered:
            await asyncio.sleep(1)
        if any(message.role is LLMRole.TOOL for message in request.messages):
            response = _completion(_follow_up_answer(lowered), request)
        elif "calculator activity" in lowered:
            response = _tool_response(
                _tool_call("calculate-browser", "calculator_calculate_expression", {"expression": "21 * 2"})
            )
        elif "approval" in lowered:
            suffix = "reject" if "reject" in lowered else "session" if "session" in lowered else "once"
            response = _tool_response(
                _tool_call(
                    f"create-{suffix}",
                    "create_file",
                    {"path": f"approval-{suffix}.txt", "content": f"{suffix}\n", "overwrite": True},
                )
            )
        elif "input required" in lowered:
            response = _tool_response(
                _tool_call(
                    "input-browser",
                    "fleetops_request_user_input",
                    {"question": "Which environment should FleetOps inspect?"},
                )
            )
        else:
            response = _completion(f"Real answer: {prompt}", request)
        for event in response_events(response):
            yield event


def _tool_call(call_id: str, name: str, arguments: dict[str, object]) -> LLMToolCall:
    return LLMToolCall(id=call_id, name=name, arguments_json=json.dumps(arguments))


def _tool_response(call: LLMToolCall) -> LLMResponse:
    return LLMResponse(
        tool_calls=(call,),
        usage=TokenUsage(input_tokens=4, output_tokens=2),
        finish_reason=FinishReason.TOOL_CALLS,
        model="fake-model",
        latency_ms=1,
    )


def _completion(answer: str, request: LLMRequest) -> LLMResponse:
    completion: dict[str, object] = {"outcome": "success", "answer": answer}
    tool_message = next(
        (message for message in reversed(request.messages) if message.role is LLMRole.TOOL),
        None,
    )
    if tool_message is not None:
        payload = json.loads(tool_message.content or "{}")
        data = payload.get("data") if isinstance(payload, dict) else None
        governance = data.get("_fleetops") if isinstance(data, dict) else None
        if isinstance(governance, dict) and governance.get("prepared_action_id"):
            completion["claimed_action_ids"] = [governance["prepared_action_id"]]
        evidence = payload.get("evidence_refs") if isinstance(payload, dict) else None
        if evidence:
            completion["evidence_refs"] = evidence
    return LLMResponse(
        text=answer,
        tool_calls=(
            _tool_call("complete-browser", "fleetops_submit_completion", completion),
        ),
        usage=TokenUsage(input_tokens=4, output_tokens=3),
        finish_reason=FinishReason.TOOL_CALLS,
        model="fake-model",
        latency_ms=1,
    )


def _follow_up_answer(prompt: str) -> str:
    if "calculator activity" in prompt:
        return "Calculated through the real tool runtime."
    if "input required" in prompt:
        return "Input accepted through the real interaction service."
    if "approval" in prompt:
        return "Approved action completed through the real tool runtime."
    return f"Real answer: {prompt}"


async def run(state_dir: Path, static_dir: Path) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    hub = SessionEventHub()
    settings = FleetOpsSettings(
        workspace_root=state_dir / "workspace",
        session_db_path=state_dir / "sessions.sqlite3",
        artifact_root=state_dir / "artifacts",
        credential_store_path=state_dir / "credentials.json",
        audit_path=state_dir / "audit.jsonl",
        trace_path=state_dir / "trace.jsonl",
        trace_enabled=False,
        _env_file=None,
    )
    application = build_fleetops_application(
        BrowserScenarioFakeLLM(),
        application_settings=settings,
        product_event_sink=hub,
    )
    app = create_webui_app(
        application,
        event_hub=hub,
        static_dir=static_dir,
    )
    server = uvicorn.Server(
        uvicorn.Config(
            DisconnectableTestApp(app),
            host="127.0.0.1",
            port=18766,
            log_level="warning",
        )
    )

    async def stop_when_requested() -> None:
        stop_file = state_dir / "stop"
        while not stop_file.exists():
            await asyncio.sleep(0.1)
        server.should_exit = True

    monitor = asyncio.create_task(stop_when_requested())
    try:
        await server.serve()
    finally:
        monitor.cancel()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--static-dir", type=Path, required=True)
    arguments = parser.parse_args()
    asyncio.run(run(arguments.state_dir, arguments.static_dir))
