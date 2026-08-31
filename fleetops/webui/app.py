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
    staged_attachment,
    attachment_draft,
    attachment_ref,
    attachment_preview,
    cancel_skill_import,
    close_session,
    confirm_skill_import,
    commands,
    delete_skill,
    health,
    replace_skill_enablements,
    sessions,
    settings,
    session_info,
    skill_detail,
    skill_import,
    skills,
    retire_skill,
    run_skills,
    thread,
    unsupported,
    usage,
    workspaces,
    projects,
    project_mutation,
    create_project_session,
    memories,
    memory_candidates,
    memory_overview,
    memory_candidate_mutation,
    memory_candidate_update,
    memory_record_mutation,
    memory_record_update,
    memory_export,
    memory_project_settings,
    memory_import,
    memory_copy,
    memory_migrate,
    memory_review_request,
    memory_reviews,
    memory_activity,
    knowledge_documents,
    knowledge_import_preflight,
    knowledge_imports,
    knowledge_import_job,
    knowledge_document,
    knowledge_document_mutation,
    knowledge_retrieval_test,
    knowledge_embedding_profile,
    knowledge_embedding_apply,
    model_providers,
    model_provider_mutation,
    model_provider_connection,
    model_provider_draft_connection,
    model_provider_configuration,
    model_profiles,
    model_profile_mutation,
    model_directory,
    model_configuration_state,
    managed_hosts,
    managed_host_mutation,
    server_groups,
    project_server_scope,
    project_server_scope_sync,
    session_server_scope,
    session_server_disconnect,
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
            response.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type, Idempotency-Key, X-Skill-Filename"
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, PATCH, DELETE, OPTIONS"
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
        Route("/api/attachments/staged", staged_attachment, methods=["POST"]),
        Route("/api/attachments/staged/{attachment_id:str}", staged_attachment, methods=["DELETE"]),
        Route("/api/attachments/drafts/{draft_id:str}", attachment_draft),
        Route("/api/attachments/{attachment_id:str}", attachment_ref),
        Route("/api/attachments/{attachment_id:str}/preview", attachment_preview),
        Route("/api/workspaces", workspaces),
        Route("/api/managed-hosts", managed_hosts, methods=["GET", "POST"]),
        Route("/api/managed-hosts/{machine_id:str}", managed_host_mutation, methods=["PATCH"]),
        Route("/api/managed-hosts/{machine_id:str}/test", managed_host_mutation, methods=["POST"]),
        Route("/api/managed-hosts/{machine_id:str}/trust", managed_host_mutation, methods=["POST"]),
        Route("/api/managed-hosts/{machine_id:str}/disconnect", managed_host_mutation, methods=["POST"]),
        Route("/api/server-groups", server_groups, methods=["GET", "POST"]),
        Route("/api/server-groups/{group_id:str}", server_groups, methods=["GET", "PATCH", "DELETE"]),
        Route("/api/projects", project_mutation, methods=["POST"]),
        Route("/api/projects", projects, methods=["GET"]),
        Route("/api/projects/{project_id:str}", project_mutation, methods=["PATCH", "DELETE"]),
        Route("/api/projects/{project_id:str}/sessions", create_project_session, methods=["POST"]),
        Route("/api/projects/{project_id:str}/server-scope", project_server_scope, methods=["GET", "PUT"]),
        Route("/api/projects/{project_id:str}/server-scope/sync", project_server_scope_sync, methods=["POST"]),
        Route("/api/sessions/{session_id:str}/server-scope", session_server_scope, methods=["GET", "PUT"]),
        Route("/api/sessions/{session_id:str}/servers/{machine_id:str}/disconnect", session_server_disconnect, methods=["POST"]),
        Route("/api/memories", memories, methods=["GET"]),
        Route("/api/memories/export", memory_export, methods=["GET"]),
        Route("/api/memories/import", memory_import, methods=["POST"]),
        Route("/api/memories/{memory_id:str}", memories, methods=["GET"]),
        Route("/api/memories/{memory_id:str}", memory_record_update, methods=["PATCH"]),
        Route("/api/memories/{memory_id:str}/copy", memory_copy, methods=["POST"]),
        Route("/api/memories/{memory_id:str}/migrate", memory_migrate, methods=["POST"]),
        Route("/api/memories/{memory_id:str}/retire", memory_record_mutation, methods=["POST"]),
        Route("/api/memories/{memory_id:str}/purge", memory_record_mutation, methods=["POST"]),
        Route("/api/memory-settings", memory_project_settings, methods=["GET", "PUT"]),
        Route("/api/memory-reviews", memory_reviews, methods=["GET"]),
        Route("/api/memory-activity", memory_activity, methods=["GET"]),
        Route("/api/memory-reviews", memory_review_request, methods=["POST"]),
        Route("/api/memory-candidates", memory_candidates, methods=["GET"]),
        Route("/api/memory-overview", memory_overview, methods=["GET"]),
        Route("/api/memory-candidates/{candidate_id:str}/confirm", memory_candidate_mutation, methods=["POST"]),
        Route("/api/memory-candidates/{candidate_id:str}/reject", memory_candidate_mutation, methods=["POST"]),
        Route("/api/memory-candidates/{candidate_id:str}", memory_candidate_update, methods=["PATCH"]),
        Route("/api/knowledge/documents", knowledge_documents, methods=["GET"]),
        Route("/api/knowledge/imports/preflight", knowledge_import_preflight, methods=["POST"]),
        Route("/api/knowledge/imports", knowledge_imports, methods=["POST"]),
        Route("/api/knowledge/import-jobs/{job_id:str}", knowledge_import_job, methods=["GET"]),
        Route("/api/knowledge/documents/{document_id:str}", knowledge_document, methods=["GET"]),
        Route("/api/knowledge/documents/{document_id:str}/{action:str}", knowledge_document_mutation, methods=["POST"]),
        Route("/api/knowledge/retrieval-tests", knowledge_retrieval_test, methods=["POST"]),
        Route("/api/knowledge/embedding-profile", knowledge_embedding_profile, methods=["GET", "PUT"]),
        Route("/api/knowledge/embedding-profile/apply", knowledge_embedding_apply, methods=["POST"]),
        Route("/api/model-providers", model_providers, methods=["GET", "POST"]),
        Route("/api/model-providers/{provider_id:str}", model_provider_mutation, methods=["PATCH", "DELETE"]),
        Route("/api/model-providers/{provider_id:str}/models", model_profiles, methods=["POST"]),
        Route("/api/model-providers/{provider_id:str}/{action:str}", model_provider_connection, methods=["POST"]),
        Route("/api/model-provider-probe/{action:str}", model_provider_draft_connection, methods=["POST"]),
        Route("/api/model-provider-configurations", model_provider_configuration, methods=["POST"]),
        Route("/api/model-provider-configurations/{provider_id:str}", model_provider_configuration, methods=["POST"]),
        Route("/api/model-profiles/{profile_id:str}", model_profile_mutation, methods=["PATCH", "DELETE"]),
        Route("/api/model-directory", model_directory),
        Route("/api/model-configuration-state", model_configuration_state),
        Route("/api/settings", settings),
        Route("/api/settings/usage", usage),
        Route("/api/skills", skills),
        Route("/api/skills/imports", skill_import, methods=["POST"]),
        Route("/api/skills/imports/{import_id:str}", cancel_skill_import, methods=["DELETE"]),
        Route("/api/skills/imports/{import_id:str}/confirm", confirm_skill_import, methods=["POST"]),
        Route("/api/skills/{skill_id:str}/enablement", replace_skill_enablements, methods=["POST"]),
        Route("/api/skills/{skill_id:str}/retire", retire_skill, methods=["POST"]),
        Route("/api/skills/{skill_id:str}/delete", delete_skill, methods=["POST"]),
        Route("/api/skills/{skill_id:str}", skill_detail),
        Route("/api/runs/{run_id:str}/skills", run_skills),
        Route("/api/commands", commands),
        Route("/api/{feature:str}", unsupported),
        Route("/api/settings/{feature:str}", unsupported),
        Route("/api/{path:path}", unsupported),
    ]
    root = static_dir or Path(__file__).with_name("dist")
    if root.is_dir():
        routes.append(Route(
            "/",
            lambda _request: FileResponse(
                root / "index.html",
                headers={
                    "Cache-Control": "no-store, max-age=0",
                    "Pragma": "no-cache",
                    "Expires": "0",
                },
            ),
        ))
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
            response = await static.get_response(path, request.scope)
            response.headers["Cache-Control"] = "no-store, max-age=0"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
            return response
        return FileResponse(
            root / "index.html",
            headers={
                "Cache-Control": "no-store, max-age=0",
                "Pragma": "no-cache",
                "Expires": "0",
            },
        )

    return serve
