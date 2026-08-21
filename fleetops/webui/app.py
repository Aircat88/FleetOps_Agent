"""Starlette application for the local FleetOps WebUI."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, Response
from starlette.routing import Route, WebSocketRoute
from starlette.staticfiles import StaticFiles

from fleetops.webui.auth import WebUITokenManager, is_local_origin
from fleetops.webui.event_hub import SessionEventHub
from fleetops.webui.http_routes import (
    bootstrap,
    artifact_content,
    close_session,
    commands,
    health,
    sessions,
    settings,
    session_info,
    thread,
    unsupported,
    usage,
    workspaces,
)
from fleetops.webui.ws_gateway import WebUIGateway


class LocalOriginMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        origin = request.headers.get("origin")
        if origin is not None and not is_local_origin(origin):
            return Response("Origin is not allowed", status_code=403)
        response = Response(status_code=204) if request.method == "OPTIONS" else await call_next(request)
        if origin is not None:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Vary"] = "Origin"
            response.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type"
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
        return response


def create_webui_app(
    application,
    *,
    event_hub: SessionEventHub,
    token_manager: WebUITokenManager | None = None,
    static_dir: Path | None = None,
    manage_lifecycle: bool = True,
) -> Starlette:
    gateway = WebUIGateway(
        application,
        event_hub=event_hub,
        tokens=token_manager or WebUITokenManager(),
    )

    @asynccontextmanager
    async def lifespan(_app: Starlette):
        if manage_lifecycle:
            await application.start()
        try:
            yield
        finally:
            if manage_lifecycle:
                await application.close()

    routes = [
        Route("/health", health),
        Route("/webui/bootstrap", bootstrap),
        WebSocketRoute("/webui/ws", gateway.websocket),
        Route("/api/sessions", sessions),
        Route("/api/sessions/{session_id:str}/webui-thread", thread),
        Route("/api/sessions/{session_id:str}/info", session_info),
        Route("/api/sessions/{session_id:str}/delete", close_session, methods=["POST", "DELETE"]),
        Route("/api/artifacts/{artifact_id:str}", artifact_content),
        Route("/api/workspaces", workspaces),
        Route("/api/settings", settings),
        Route("/api/settings/usage", usage),
        Route("/api/commands", commands),
        Route("/api/{feature:str}", unsupported),
        Route("/api/settings/{feature:str}", unsupported),
        Route("/api/{path:path}", unsupported),
    ]
    root = static_dir or Path(__file__).with_name("dist")
    if root.is_dir():
        routes.append(Route("/", lambda _request: FileResponse(root / "index.html")))
        routes.append(Route("/{path:path}", _spa_or_static(root)))
    app = Starlette(routes=routes, lifespan=lifespan)
    app.state.gateway = gateway
    app.add_middleware(LocalOriginMiddleware)
    return app


def _spa_or_static(root: Path):
    static = StaticFiles(directory=root)

    async def serve(request: Request) -> Response:
        path = request.path_params["path"]
        candidate = (root / path).resolve()
        try:
            candidate.relative_to(root.resolve())
        except ValueError:
            return Response("Not found", status_code=404)
        if candidate.is_file():
            return await static.get_response(path, request.scope)
        return FileResponse(root / "index.html")

    return serve
