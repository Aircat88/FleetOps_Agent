"""FleetOps WebUI REST handlers."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from fleetops.agents.fleetops.session_schemas import SessionServiceError
from fleetops.webui.auth import bearer_token, is_local_origin
from fleetops.webui.projections import session_payload, thread_payload


def _json(data: Any, status_code: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status_code, headers={"Cache-Control": "no-store"})


def _authorized(request: Request) -> bool:
    gateway = request.app.state.gateway
    return is_local_origin(request.headers.get("origin")) and gateway.tokens.validate(
        bearer_token(request.headers.get("authorization"))
    )


def _reject_auth() -> JSONResponse:
    return _json({"error": {"code": "unauthorized", "message": "Authorization failed"}}, 401)


def _service_error(exc: SessionServiceError) -> JSONResponse:
    status = 404 if exc.code.value == "session_not_found" else 409
    return _json({"error": {"code": exc.code.value, "message": str(exc)}}, status)


async def health(_request: Request) -> JSONResponse:
    return _json({"status": "ok", "service": "fleetops-webui"})


async def bootstrap(request: Request) -> JSONResponse:
    if not is_local_origin(request.headers.get("origin")):
        return _reject_auth()
    gateway = request.app.state.gateway
    issued = gateway.tokens.issue()
    return _json(
        {
            "token": issued.value,
            "expires_at": issued.expires_at.isoformat(),
            "ws_path": "/webui/ws",
            "actor_id": gateway.actor_id,
            "environment_id": gateway.environment_id,
            "model_display_name": gateway.application.runtime.model_id,
            "limits": {"message_chars": 64_000, "frame_bytes": gateway.max_frame_bytes},
        }
    )


async def sessions(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    gateway = request.app.state.gateway
    values = await gateway.application.sessions.list_sessions(actor_id=gateway.actor_id)
    return _json({"sessions": [session_payload(item) for item in values]})


async def thread(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    gateway = request.app.state.gateway
    try:
        limit = int(request.query_params.get("limit") or 500)
        before = (
            int(request.query_params["before"])
            if "before" in request.query_params
            else None
        )
    except (TypeError, ValueError):
        return _json(
            {"error": {"code": "invalid_request", "message": "limit and before must be integers"}},
            422,
        )
    try:
        result = await gateway.application.sessions.resume_session(
            session_id=request.path_params["session_id"], actor_id=gateway.actor_id
        )
    except SessionServiceError as exc:
        return _service_error(exc)
    return _json(thread_payload(result, limit=limit, before=before))


async def close_session(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    gateway = request.app.state.gateway
    try:
        body = await request.json() if request.method == "POST" else {}
        revision = int(body.get("revision") or request.query_params.get("revision") or 0)
        if revision < 1:
            return _json({"error": {"code": "invalid_revision", "message": "revision is required"}}, 422)
        await gateway.application.sessions.close_session(
            session_id=request.path_params["session_id"],
            actor_id=gateway.actor_id,
            expected_revision=revision,
        )
    except SessionServiceError as exc:
        return _service_error(exc)
    except (TypeError, ValueError):
        return _json({"error": {"code": "invalid_request", "message": "Invalid request"}}, 422)
    return _json({"closed": True})


async def workspaces(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    gateway = request.app.state.gateway
    return _json(
        {
            "default_workspace_root": str(gateway.application.default_workspace_root),
            "machines": list(gateway.application.sessions.list_machines()),
            "controls": {
                "workspace": True,
                "machine_scope": True,
                "mode": True,
            },
        }
    )


async def settings(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    gateway = request.app.state.gateway
    return _json(
        {
            "supported": True,
            "environment_id": gateway.environment_id,
            "model_id": gateway.application.runtime.model_id,
            "policy_version": gateway.application.runtime.policy_version,
            "default_workspace_root": str(gateway.application.default_workspace_root),
            "persistence": "sqlite",
            "local_only": True,
            "ssh_host_key_verified": False,
        }
    )


async def usage(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    gateway = request.app.state.gateway
    values = await gateway.application.sessions.list_sessions(actor_id=gateway.actor_id)
    return _json(
        {
            "sessions": [
                {"session_id": item.session_id, "usage": asdict(item.usage)}
                for item in values
            ]
        }
    )


async def commands(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    return _json(
        {
            "commands": [
                {"name": "new", "description": "新建会话"},
                {"name": "cancel", "description": "取消当前运行"},
            ]
        }
    )


async def unsupported(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    return _json(
        {
            "supported": False,
            "feature": request.path_params.get("feature")
            or request.path_params.get("path")
            or "unknown",
            "message": "此功能在 FleetOps WebUI 第一版中暂未支持。",
        }
    )


async def no_content(_request: Request) -> Response:
    return Response(status_code=204)
