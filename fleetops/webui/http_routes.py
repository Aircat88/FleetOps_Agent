"""FleetOps WebUI REST handlers."""

from __future__ import annotations

from dataclasses import asdict
import time
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from fleetops.agents.fleetops.session_schemas import SessionErrorCode, SessionServiceError
from fleetops.agents.fleetops.session_store import SessionStatus, SessionMode
from fleetops.application.services.skill_service import SkillServiceError
from fleetops.application.services.project_service import ProjectServiceError
from fleetops.infrastructure.attachments.service import AttachmentError
from fleetops.webui.auth import bearer_token, is_local_origin
from fleetops.webui.projections import session_display_payload, thread_payload
from fleetops.plugins.memory.module import MEMORY_SERVICE
from fleetops.plugins.knowledge.module import KNOWLEDGE_SERVICE
from fleetops.application.services.memory_service import MemoryServiceError
from fleetops.application.services.knowledge_service import KnowledgeServiceError
from fleetops.domain.memory import MemoryCandidateStatus, MemoryScope
from fleetops.application.managed_host_contracts import (
    HostGroupCreateRequest,
    HostGroupDeleteRequest,
    HostGroupUpdateRequest,
    HostKeyTrustRequest,
    HostReachability,
    ManagedHostCreateRequest,
    ManagedHostUpdateRequest,
    Phase10ApiErrorCode,
    ProjectServerScopeUpdateRequest,
    ProjectServerScopeSyncRequest,
    SessionServerScopeUpdateRequest,
)
from fleetops.application.services.managed_host_service import ManagedHostServiceError
from fleetops.application.ports.remote_access import RemoteAccessError
from fleetops.model_configuration.service import ModelConfigurationError
from pydantic import ValidationError


WEBUI_CAPABILITIES = {
    "attachments": True,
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


def _model_configuration_error(exc: ModelConfigurationError) -> JSONResponse:
    status = 409 if exc.code in {"settings_conflict", "model_in_use"} else 404 if exc.code in {
        "provider_not_found", "profile_not_found"
    } else 502 if exc.code in {"connection_failed", "model_discovery_failed"} else 422
    return _json({"error": {"code": exc.code, "message": str(exc)}}, status)


def _model_configuration(request: Request):
    return request.app.state.gateway.application.model_configuration


def _skill_error(exc: SkillServiceError) -> JSONResponse:
    status = 409 if exc.code in {"stale_revision", "skill_enabled", "import_not_confirmable"} else 422
    if exc.code in {"import_not_found", "selected_skill_invalid"}:
        status = 404
    if exc.code == "import_expired":
        status = 410
    return _json({"error": {"code": exc.code, "message": exc.safe_message}}, status)


def _memory_error(exc: MemoryServiceError) -> JSONResponse:
    status = 404 if exc.code in {"memory_not_found"} else 409 if exc.code in {"memory_revision_conflict", "memory_candidate_resolved"} else 403 if exc.code in {"memory_disabled", "memory_scope_denied"} else 503
    return _json({"error": {"code": exc.code, "message": exc.safe_message}}, status)


def _knowledge_error(exc: KnowledgeServiceError) -> JSONResponse:
    status = 404 if exc.code == "knowledge_not_found" else 403 if exc.code in {"knowledge_disabled", "knowledge_scope_denied"} else 409 if exc.code in {"knowledge_duplicate", "knowledge_purge_denied", "knowledge_purge_confirmation"} else 422 if exc.code in {"invalid_request", "knowledge_replace_count_invalid", "knowledge_capacity_exceeded", "knowledge_type_unsupported", "knowledge_file_too_large"} else 503
    return _json({"error": {"code": exc.code, "message": exc.safe_message}}, status)


def _managed_host_error(exc: ManagedHostServiceError) -> JSONResponse:
    status = 404 if exc.code is Phase10ApiErrorCode.HOST_NOT_FOUND else 409
    if exc.code in {
        Phase10ApiErrorCode.HOST_KEY_UNTRUSTED,
        Phase10ApiErrorCode.HOST_KEY_MISMATCH,
        Phase10ApiErrorCode.PROJECT_SCOPE_DENIED,
        Phase10ApiErrorCode.SESSION_SCOPE_DENIED,
    }:
        status = 403
    return _json({"error": {"code": exc.code.value, "message": exc.safe_message}}, status)


def _managed_hosts(request: Request):
    service = request.app.state.gateway.application.managed_hosts
    if service is None:
        return None
    return service


def _memory_service(request: Request):
    registry = request.app.state.gateway.application.plugin_registry
    if registry is None:
        return None
    try:
        return registry.require(MEMORY_SERVICE)
    except KeyError:
        return None


def _knowledge_service(request: Request):
    registry = request.app.state.gateway.application.plugin_registry
    if registry is None:
        return None
    try:
        return registry.require(KNOWLEDGE_SERVICE)
    except KeyError:
        return None


async def _memory_access(request: Request):
    project_id = str(request.query_params.get("project_id") or "")
    session_id = str(request.query_params.get("session_id") or "webui-memory")
    return await _memory_access_for_project(request, project_id, session_id)


async def _memory_access_for_project(
    request: Request, project_id: str, session_id: str = "webui-memory"
):
    if not project_id:
        raise MemoryServiceError("memory_scope_denied", "An active project is required.")
    application = request.app.state.gateway.application
    if application.projects is None:
        raise MemoryServiceError("memory_scope_denied", "An active project is required.")
    try:
        return await application.projects.access_context(
            project_id=project_id,
            actor_id=request.app.state.gateway.actor_id,
            session_id=session_id,
            environment_id=request.app.state.gateway.environment_id,
        )
    except ProjectServiceError as exc:
        raise MemoryServiceError(exc.code, exc.safe_message) from exc


async def _knowledge_access_for_project(request: Request, project_id: str, session_id: str = "webui-knowledge"):
    if not project_id:
        raise KnowledgeServiceError("knowledge_scope_denied", "An active project is required.")
    application = request.app.state.gateway.application
    if application.projects is None:
        raise KnowledgeServiceError("knowledge_scope_denied", "An active project is required.")
    try:
        return await application.projects.access_context(
            project_id=project_id, actor_id=request.app.state.gateway.actor_id,
            session_id=session_id, environment_id=request.app.state.gateway.environment_id,
        )
    except ProjectServiceError as exc:
        raise KnowledgeServiceError(exc.code, exc.safe_message) from exc


async def _memory_access_for_candidate(request: Request, service, candidate_id: str):
    """Use the original candidate session only when a settings request has no open project."""

    project_id = str(request.query_params.get("project_id") or "")
    if project_id:
        session_id = str(request.query_params.get("session_id") or "webui-memory")
        return await _memory_access_for_project(request, project_id, session_id)
    origin = await service.candidate_origin(request.app.state.gateway.actor_id, candidate_id)
    if origin is None:
        raise MemoryServiceError("memory_scope_denied", "The candidate source project is unavailable.")
    return await _memory_access_for_project(request, origin[0], origin[1])


async def _memory_mutation(
    request: Request, service, access, operation: str, *, status_code: int = 200,
) -> tuple[str | None, JSONResponse | None]:
    """Return a durable replay before any Memory mutation is attempted."""

    key = request.headers.get("idempotency-key")
    if not key:
        return None, _json({"error": {
            "code": "idempotency_required", "message": "Idempotency-Key is required.",
        }}, 422)
    replay = await service.idempotency_response(access, operation=operation, key=key)
    return key, (_json(replay, status_code) if replay is not None else None)


async def _save_memory_mutation(
    service, access, operation: str, key: str, value: dict[str, object],
) -> None:
    await service.save_idempotency_response(access, operation=operation, key=key, value=value)


def _candidate_payload(item) -> dict[str, object]:
    return {
        "candidate_id": item.candidate_id, "scope": item.scope.value, "project_id": item.project_id,
        "kind": item.kind.value, "title": item.title, "content": item.content,
        "applicable_conditions": item.applicable_conditions,
        "sources": [{"source_kind": source.source_kind, "citation": source.citation, "version": source.version, "available": source.available} for source in item.sources],
        "status": item.status.value, "revision": item.revision, "content_hash": item.content_hash,
        "reason": item.reason, "created_at": item.created_at.isoformat(), "updated_at": item.updated_at.isoformat(),
    }


def _record_payload(record, revision=None) -> dict[str, object]:
    active = revision or (record.revisions[0] if record.revisions else None)
    return {
        "memory_id": record.memory_id, "scope": record.scope.value, "project_id": record.project_id,
        "kind": record.kind.value, "status": record.status.value, "active_revision": record.active_revision,
        "title": active.title if active else None, "content": active.content if active else None,
        "applicable_conditions": active.applicable_conditions if active else None,
        "revision_id": active.revision_id if active else None,
        "sources": [{"source_kind": source.source_kind, "citation": source.citation, "version": source.version, "available": source.available} for source in (active.sources if active else ())],
        "relations": [{"relation": relation.value, "memory_id": related} for relation, related in record.relations],
        "created_at": record.created_at.isoformat() if record.created_at else None,
        "updated_at": record.updated_at.isoformat() if record.updated_at else None,
        "last_used_at": record.last_used_at.isoformat() if record.last_used_at else None,
    }


async def memories(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _memory_service(request)
    if service is None:
        return _json({"error": {"code": "memory_disabled", "message": "Memory is not installed."}}, 503)
    try:
        access = await _memory_access(request)
        if request.path_params.get("memory_id"):
            revision = await service.read(access, request.path_params["memory_id"])
            record = await service.get_record(access, request.path_params["memory_id"])
            return _json(_record_payload(record, revision)) if record is not None else _json({"error": {"code": "memory_not_found", "message": "Memory record was not found."}}, 404)
        values = await service.list_records(access)
        return _json({"memories": [_record_payload(item) for item in values]})
    except MemoryServiceError as exc:
        return _memory_error(exc)


async def memory_candidates(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _memory_service(request)
    if service is None:
        return _json({"error": {"code": "memory_disabled", "message": "Memory is not installed."}}, 503)
    try:
        access = await _memory_access(request)
        values = await service.list_candidates(access, statuses=(MemoryCandidateStatus.PENDING,))
        return _json({"candidates": [_candidate_payload(item) for item in values]})
    except MemoryServiceError as exc:
        return _memory_error(exc)


async def memory_overview(request: Request) -> JSONResponse:
    """List the authenticated actor's memory without requiring an open Session."""

    if not _authorized(request):
        return _reject_auth()
    service = _memory_service(request)
    if service is None:
        return _json({"error": {"code": "memory_disabled", "message": "Memory is not installed."}}, 503)
    try:
        actor_id = request.app.state.gateway.actor_id
        memories, candidates = await service.list_actor_overview(actor_id)
        return _json({
            "memories": [_record_payload(item) for item in memories],
            "candidates": [_candidate_payload(item) for item in candidates],
        })
    except MemoryServiceError as exc:
        return _memory_error(exc)


async def memory_candidate_mutation(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _memory_service(request)
    if service is None:
        return _json({"error": {"code": "memory_disabled", "message": "Memory is not installed."}}, 503)
    try:
        candidate_id = request.path_params["candidate_id"]
        access = await _memory_access_for_candidate(request, service, candidate_id)
        body = await request.json()
        candidate = await service.get_candidate(access, candidate_id)
        if request.url.path.endswith("/reject"):
            operation = "memory_candidate_reject:" + candidate_id
            key, replay = await _memory_mutation(request, service, access, operation)
            if replay is not None:
                return replay
            assert key is not None
            result = await service.reject(access, candidate_id, reason=str(body.get("reason") or "user_rejected"))
            response = {"candidate": _candidate_payload(result)}
            await _save_memory_mutation(service, access, operation, key, response)
            return _json(response)
        scope = MemoryScope(str(body.get("scope_kind") or body.get("scope") or candidate.scope.value))
        operation = "memory_candidate_confirm:" + candidate_id
        idempotency_key, replay = await _memory_mutation(request, service, access, operation, status_code=201)
        if replay is not None:
            return replay
        assert idempotency_key is not None
        record, revision = await service.confirm(access, candidate_id, expected_revision=int(body.get("expected_revision", 0)), content_hash=str(body.get("content_hash") or ""), scope=scope)
        response = {"memory": _record_payload(record, revision)}
        await service.save_idempotency_response(access, operation=operation, key=idempotency_key, value=response)
        return _json(response, 201)
    except MemoryServiceError as exc:
        return _memory_error(exc)
    except (TypeError, ValueError):
        return _json({"error": {"code": "invalid_request", "message": "Invalid memory request."}}, 422)


async def memory_candidate_update(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _memory_service(request)
    if service is None:
        return _json({"error": {"code": "memory_disabled", "message": "Memory is not installed."}}, 503)
    try:
        from fleetops.application.ports.memory import CandidateUpdate
        body = await request.json()
        candidate_id = request.path_params["candidate_id"]
        access = await _memory_access_for_candidate(request, service, candidate_id)
        operation = "memory_candidate_update:" + candidate_id
        key, replay = await _memory_mutation(request, service, access, operation)
        if replay is not None:
            return replay
        assert key is not None
        candidate = await service.update_candidate(access, candidate_id, CandidateUpdate(
            expected_revision=int(body["expected_revision"]), content_hash=str(body["content_hash"]),
            title=str(body["title"]), content=str(body["content"]),
            applicable_conditions=str(body.get("applicable_conditions") or ""),
            suggested_scope=MemoryScope(str(body.get("scope") or "project")),
            reason=str(body.get("reason") or "user_edit"),
        ))
        response = {"candidate": _candidate_payload(candidate)}
        await _save_memory_mutation(service, access, operation, key, response)
        return _json(response)
    except MemoryServiceError as exc:
        return _memory_error(exc)
    except (KeyError, TypeError, ValueError):
        return _json({"error": {"code": "invalid_request", "message": "Invalid memory candidate update."}}, 422)


async def memory_record_mutation(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _memory_service(request)
    if service is None:
        return _json({"error": {"code": "memory_disabled", "message": "Memory is not installed."}}, 503)
    try:
        access = await _memory_access(request)
        memory_id = request.path_params["memory_id"]
        if request.url.path.endswith("/purge"):
            body = await request.json()
            if str(body.get("confirm_memory_id") or "") != memory_id:
                return _json({"error": {"code": "purge_confirmation_required", "message": "Enter the memory ID to confirm purge."}}, 422)
            operation = "memory_purge:" + memory_id
            key, replay = await _memory_mutation(request, service, access, operation)
            if replay is not None:
                return replay
            assert key is not None
            await service.purge(access, memory_id)
            response = {"purged": True, "memory_id": memory_id, "backup_boundary": "Existing SQLite backups and user exports are not erased."}
            await _save_memory_mutation(service, access, operation, key, response)
            return _json(response)
        operation = "memory_retire:" + memory_id
        key, replay = await _memory_mutation(request, service, access, operation)
        if replay is not None:
            return replay
        assert key is not None
        record = await service.retire(access, memory_id)
        response = {"memory": _record_payload(record)}
        await _save_memory_mutation(service, access, operation, key, response)
        return _json(response)
    except MemoryServiceError as exc:
        return _memory_error(exc)


async def memory_record_update(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _memory_service(request)
    if service is None:
        return _json({"error": {"code": "memory_disabled", "message": "Memory is not installed."}}, 503)
    try:
        from fleetops.application.ports.memory import MemoryRevisionInput
        from fleetops.domain.memory import MemoryKind
        access = await _memory_access(request)
        body = await request.json()
        operation = "memory_revise:" + request.path_params["memory_id"]
        key, replay = await _memory_mutation(request, service, access, operation)
        if replay is not None:
            return replay
        assert key is not None
        record, revision = await service.revise(access, request.path_params["memory_id"], MemoryRevisionInput(
            expected_active_revision=int(body["expected_active_revision"]),
            title=str(body["title"]), content=str(body["content"]),
            applicable_conditions=str(body.get("applicable_conditions") or ""),
            kind=MemoryKind(str(body["kind"])),
        ))
        response = {"memory": _record_payload(record, revision)}
        await _save_memory_mutation(service, access, operation, key, response)
        return _json(response)
    except MemoryServiceError as exc:
        return _memory_error(exc)
    except (KeyError, TypeError, ValueError):
        return _json({"error": {"code": "invalid_request", "message": "Invalid memory revision."}}, 422)


async def memory_export(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _memory_service(request)
    if service is None:
        return _json({"error": {"code": "memory_disabled", "message": "Memory is not installed."}}, 503)
    try:
        return _json({"schema_version": 2, "records": list(await service.export_records(await _memory_access(request)))})
    except MemoryServiceError as exc:
        return _memory_error(exc)


async def memory_project_settings(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _memory_service(request)
    if service is None:
        return _json({"error": {"code": "memory_disabled", "message": "Memory is not installed."}}, 503)
    try:
        access = await _memory_access(request)
        if request.method == "GET":
            value = await service.project_settings(access)
        else:
            body = await request.json()
            enabled = body.get("enabled")
            revision = body.get("expected_revision")
            if not isinstance(enabled, bool) or not isinstance(revision, int) or revision < 0:
                raise ValueError("invalid memory project settings")
            key, replay = await _memory_mutation(request, service, access, "memory_project_settings")
            if replay is not None:
                return replay
            assert key is not None
            value = await service.set_project_enabled(
                access, enabled=enabled, expected_revision=revision
            )
            response = {"enabled": value.enabled, "revision": value.revision}
            await _save_memory_mutation(service, access, "memory_project_settings", key, response)
            return _json(response)
        return _json({"enabled": value.enabled, "revision": value.revision})
    except MemoryServiceError as exc:
        return _memory_error(exc)
    except (TypeError, ValueError):
        return _json({"error": {"code": "invalid_request", "message": "Invalid memory project settings."}}, 422)


async def memory_import(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _memory_service(request)
    if service is None:
        return _json({"error": {"code": "memory_disabled", "message": "Memory is not installed."}}, 503)
    try:
        body = await request.json()
        records = body.get("records", ())
        if not isinstance(records, list):
            raise ValueError("records must be a list")
        access = await _memory_access(request)
        key, replay = await _memory_mutation(request, service, access, "memory_import", status_code=201)
        if replay is not None:
            return replay
        assert key is not None
        candidates = await service.import_as_candidates(
            access, tuple(item for item in records if isinstance(item, dict))
        )
        response = {"candidates": [_candidate_payload(item) for item in candidates]}
        await _save_memory_mutation(service, access, "memory_import", key, response)
        return _json(response, 201)
    except MemoryServiceError as exc:
        return _memory_error(exc)
    except (TypeError, ValueError):
        return _json({"error": {"code": "invalid_request", "message": "Invalid memory import."}}, 422)


async def memory_copy(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _memory_service(request)
    if service is None:
        return _json({"error": {"code": "memory_disabled", "message": "Memory is not installed."}}, 503)
    try:
        source = await _memory_access(request)
        body = await request.json()
        operation = "memory_copy:" + request.path_params["memory_id"]
        key, replay = await _memory_mutation(request, service, source, operation, status_code=201)
        if replay is not None:
            return replay
        assert key is not None
        target = await _memory_access_for_project(
            request, str(body["target_project_id"]), str(body.get("target_session_id") or "webui-memory"),
        )
        candidate = await service.copy_to_project(
            source, target, request.path_params["memory_id"],
            target_scope=MemoryScope(str(body.get("scope") or "project")),
        )
        response = {"candidate": _candidate_payload(candidate)}
        await _save_memory_mutation(service, source, operation, key, response)
        return _json(response, 201)
    except MemoryServiceError as exc:
        return _memory_error(exc)
    except (KeyError, TypeError, ValueError):
        return _json({"error": {"code": "invalid_request", "message": "Invalid memory copy."}}, 422)


async def memory_migrate(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _memory_service(request)
    if service is None:
        return _json({"error": {"code": "memory_disabled", "message": "Memory is not installed."}}, 503)
    try:
        source = await _memory_access(request)
        body = await request.json()
        operation = "memory_migrate:" + request.path_params["memory_id"]
        key, replay = await _memory_mutation(request, service, source, operation, status_code=201)
        if replay is not None:
            return replay
        assert key is not None
        target = await _memory_access_for_project(
            request, str(body["target_project_id"]), str(body.get("target_session_id") or "webui-memory"),
        )
        candidate = await service.migrate_to_project(
            source, target, request.path_params["memory_id"],
            target_scope=MemoryScope(str(body.get("scope") or "project")),
        )
        response = {"candidate": _candidate_payload(candidate)}
        await _save_memory_mutation(service, source, operation, key, response)
        return _json(response, 201)
    except MemoryServiceError as exc:
        return _memory_error(exc)
    except (KeyError, TypeError, ValueError):
        return _json({"error": {"code": "invalid_request", "message": "Invalid memory migration."}}, 422)


async def memory_review_request(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _memory_service(request)
    if service is None:
        return _json({"error": {"code": "memory_disabled", "message": "Memory is not installed."}}, 503)
    try:
        body = await request.json()
        access = await _memory_access(request)
        key, replay = await _memory_mutation(request, service, access, "memory_review_request", status_code=202)
        if replay is not None:
            return replay
        assert key is not None
        job = await service.request_review(
            access, focus=str(body.get("focus") or ""),
        )
        response = {"job": {
            "job_id": job.job_id, "status": job.status,
            "trigger": job.trigger.value, "session_id": job.session_id,
        }}
        await _save_memory_mutation(service, access, "memory_review_request", key, response)
        return _json(response, 202)
    except MemoryServiceError as exc:
        return _memory_error(exc)
    except (TypeError, ValueError):
        return _json({"error": {"code": "invalid_request", "message": "Invalid review request."}}, 422)


async def memory_reviews(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _memory_service(request)
    if service is None:
        return _json({"error": {"code": "memory_disabled", "message": "Memory is not installed."}}, 503)
    try:
        access = await _memory_access(request)
        jobs = await service.review_jobs(access)
        return _json({"jobs": [{
            "job_id": item.job_id, "status": item.status,
            "trigger": item.trigger.value, "session_id": item.session_id,
            "candidate_count": item.result_count,
            "error_code": item.last_error_code,
            "created_at": item.created_at.isoformat(),
        } for item in jobs]})
    except MemoryServiceError as exc:
        return _memory_error(exc)


async def memory_activity(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _memory_service(request)
    if service is None:
        return _json({"error": {"code": "memory_disabled", "message": "Memory is not installed."}}, 503)
    try:
        access = await _memory_access(request)
        values = await service.activity(access)
        return _json({"activities": [{
            "activity_id": item.activity_id,
            "session_id": item.session_id,
            "kind": item.kind.value,
            "title": item.title,
            "status": item.status,
            "memory_id": item.memory_id,
            "candidate_id": item.candidate_id,
            "created_at": item.created_at.isoformat(),
        } for item in values]})
    except MemoryServiceError as exc:
        return _memory_error(exc)


def _knowledge_document_payload(item, *, chunks: int | None = None, active_version: int | None = None) -> dict[str, object]:
    return {
        "document_id": item.document_id, "project_id": item.project_id, "title": item.title,
        "media_type": item.media_type, "status": item.status.value,
        "active_version_id": item.active_version_id,
        "created_at": item.created_at.isoformat(), "updated_at": item.updated_at.isoformat(),
        "chunk_count": chunks,
        "active_version": active_version,
        "error_code": item.last_error_code,
    }


def _knowledge_job_payload(item) -> dict[str, object]:
    return {
        "job_id": item.job_id, "project_id": item.project_id, "document_id": item.document_id,
        "version_id": item.version_id, "stage": item.stage.value, "status": item.status.value,
        "progress": item.progress, "attempts": item.attempts, "error_code": item.error_code,
        "created_at": item.created_at.isoformat(), "updated_at": item.updated_at.isoformat(),
    }


async def knowledge_documents(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _knowledge_service(request)
    if service is None:
        return _json({"error": {"code": "knowledge_disabled", "message": "Knowledge is not installed."}}, 503)
    try:
        project_id = str(request.query_params.get("project_id") or "")
        access = await _knowledge_access_for_project(request, project_id, str(request.query_params.get("session_id") or "webui-knowledge"))
        values = await service.documents(access, status=request.query_params.get("status") or None, media_type=request.query_params.get("type") or None, query=str(request.query_params.get("q") or ""))
        cursor = request.query_params.get("cursor")
        offset = int(cursor) if cursor else 0
        if offset < 0:
            raise ValueError("cursor must not be negative")
        page_size = 50
        page_values = values[offset:offset + page_size]
        next_cursor = str(offset + page_size) if offset + page_size < len(values) else None
        all_values = await service.documents(access)
        payload = []
        counts = {"ready": 0, "processing": 0, "degraded": 0, "failed": 0, "archived": 0}
        for item in all_values:
            counts[item.status.value] = counts.get(item.status.value, 0) + 1
        for item in page_values:
            payload.append(_knowledge_document_payload(item, chunks=item.chunk_count, active_version=item.active_version_no))
        return _json({"documents": payload, "counts": counts, "next_cursor": next_cursor})
    except KnowledgeServiceError as exc:
        return _knowledge_error(exc)
    except ValueError:
        return _json({"error": {"code": "invalid_cursor", "message": "Knowledge document cursor is invalid."}}, 422)


async def knowledge_import_preflight(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _knowledge_service(request)
    if service is None:
        return _json({"error": {"code": "knowledge_disabled", "message": "Knowledge is not installed."}}, 503)
    try:
        body = await request.json()
        project_id = str(body.get("project_id") or "")
        access = await _knowledge_access_for_project(request, project_id, str(body.get("session_id") or "webui-knowledge"))
        values = await service.preflight(access, tuple(str(value) for value in body.get("attachment_ids", ())), replace_document_id=body.get("replace_document_id"))
        return _json({"files": [{"attachment_id": item.attachment_id, "display_name": item.display_name, "media_type": item.media_type, "byte_count": item.byte_count, "source_sha256": item.source_sha256[:12], "parser_id": item.parser_id, "duplicate_document_id": item.duplicate_document_id} for item in values]})
    except KnowledgeServiceError as exc:
        return _knowledge_error(exc)
    except (TypeError, ValueError):
        return _json({"error": {"code": "invalid_request", "message": "Invalid knowledge import preflight."}}, 422)


async def knowledge_imports(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _knowledge_service(request)
    if service is None:
        return _json({"error": {"code": "knowledge_disabled", "message": "Knowledge is not installed."}}, 503)
    key = request.headers.get("idempotency-key")
    if not key:
        return _json({"error": {"code": "idempotency_required", "message": "Idempotency-Key is required."}}, 422)
    try:
        body = await request.json()
        project_id = str(body.get("project_id") or "")
        access = await _knowledge_access_for_project(request, project_id, str(body.get("session_id") or "webui-knowledge"))
        attachment_ids = tuple(str(value) for value in body.get("attachment_ids", ()))
        if not attachment_ids:
            attachment_ids = (str(body.get("attachment_id") or ""),)
        if not all(attachment_ids):
            raise KnowledgeServiceError("invalid_request", "Choose at least one staged file.")
        replacement = body.get("replace_document_id")
        jobs = await service.create_imports(
            access, attachment_ids=attachment_ids, title=str(body.get("title") or ""),
            replace_document_id=str(replacement) if replacement else None, idempotency_key=key,
        )
        return _json({"jobs": [_knowledge_job_payload(item) for item in jobs]}, 202)
    except KnowledgeServiceError as exc:
        return _knowledge_error(exc)
    except (TypeError, ValueError):
        return _json({"error": {"code": "invalid_request", "message": "Invalid knowledge import."}}, 422)


async def knowledge_import_job(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _knowledge_service(request)
    if service is None:
        return _json({"error": {"code": "knowledge_disabled", "message": "Knowledge is not installed."}}, 503)
    try:
        access = await _knowledge_access_for_project(request, str(request.query_params.get("project_id") or ""), str(request.query_params.get("session_id") or "webui-knowledge"))
        item = await service.import_job(access, request.path_params["job_id"])
        return _json({"job": _knowledge_job_payload(item)}) if item else _json({"error": {"code": "knowledge_not_found", "message": "Knowledge job was not found."}}, 404)
    except KnowledgeServiceError as exc:
        return _knowledge_error(exc)


async def knowledge_document(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _knowledge_service(request)
    if service is None:
        return _json({"error": {"code": "knowledge_disabled", "message": "Knowledge is not installed."}}, 503)
    try:
        access = await _knowledge_access_for_project(request, str(request.query_params.get("project_id") or ""), str(request.query_params.get("session_id") or "webui-knowledge"))
        detail = await service.document_detail(access, request.path_params["document_id"])
        if detail is None:
            return _json({"error": {"code": "knowledge_not_found", "message": "Knowledge document was not found."}}, 404)
        document, versions, chunks, generation = detail
        return _json({"document": _knowledge_document_payload(document, chunks=document.chunk_count, active_version=document.active_version_no), "versions": [{"version_id": value.version_id, "version_no": value.version_no, "state": value.state.value, "parser_id": value.parser_id, "parser_version": value.parser_version, "chunk_profile_id": value.chunk_profile_id, "embedding_profile_id": value.embedding_profile_id, "created_at": value.created_at.isoformat()} for value in versions], "chunks": [{"chunk_id": value.chunk_id, "citation_id": value.citation_id, "ordinal": value.ordinal, "location": value.location_label, "text": value.text[:2000]} for value in chunks], "generation": {"generation_id": generation.generation_id, "state": generation.state.value, "chunk_count": generation.chunk_count, "dimension": generation.vector_dimension} if generation else None})
    except KnowledgeServiceError as exc:
        return _knowledge_error(exc)


async def knowledge_document_mutation(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _knowledge_service(request)
    if service is None:
        return _json({"error": {"code": "knowledge_disabled", "message": "Knowledge is not installed."}}, 503)
    key = request.headers.get("idempotency-key")
    if not key:
        return _json({"error": {"code": "idempotency_required", "message": "Idempotency-Key is required."}}, 422)
    try:
        body = await request.json() if request.method == "POST" else {}
        access = await _knowledge_access_for_project(request, str(request.query_params.get("project_id") or body.get("project_id") or ""), str(body.get("session_id") or request.query_params.get("session_id") or "webui-knowledge"))
        action = request.path_params["action"]
        document_id = request.path_params["document_id"]
        operation = f"knowledge_{action}:{document_id}"
        replay = await service.idempotency_response(access, operation=operation, key=key)
        if replay is not None:
            return _json(replay, 202 if "job" in replay else 200)
        if action == "archive":
            await service.archive(access, document_id)
            response = {"archived": True}
            await service.save_idempotency_response(access, operation=operation, key=key, response=response)
            return _json(response)
        if action == "restore":
            response = {"job": _knowledge_job_payload(await service.restore(access, document_id, idempotency_key=key))}
            await service.save_idempotency_response(access, operation=operation, key=key, response=response)
            return _json(response, 202)
        if action == "rebuild":
            response = {"job": _knowledge_job_payload(await service.rebuild(access, document_id, idempotency_key=key))}
            await service.save_idempotency_response(access, operation=operation, key=key, response=response)
            return _json(response, 202)
        if action == "purge":
            await service.purge(access, document_id, confirmation=str(body.get("confirm_document_id") or ""))
            response = {"purged": True}
            await service.save_idempotency_response(access, operation=operation, key=key, response=response)
            return _json(response)
        return _json({"error": {"code": "invalid_request", "message": "Invalid knowledge operation."}}, 422)
    except KnowledgeServiceError as exc:
        return _knowledge_error(exc)


async def knowledge_retrieval_test(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _knowledge_service(request)
    if service is None:
        return _json({"error": {"code": "knowledge_disabled", "message": "Knowledge is not installed."}}, 503)
    try:
        body = await request.json()
        access = await _knowledge_access_for_project(request, str(body.get("project_id") or ""), str(body.get("session_id") or "webui-knowledge"))
        values, semantic_unavailable = await service.search(access, str(body.get("query") or ""), limit=min(int(body.get("limit") or 5), 5))
        return _json({"results": [{"citation_id": value.citation_id, "citation": value.citation, "title": value.title, "version": value.version, "location": value.location, "snippet": value.snippet, "match_reasons": list(value.match_reasons), "score": value.score} for value in values], "semantic_unavailable": semantic_unavailable})
    except KnowledgeServiceError as exc:
        return _knowledge_error(exc)


async def knowledge_embedding_profile(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _knowledge_service(request)
    if service is None:
        return _json({"error": {"code": "knowledge_disabled", "message": "Knowledge is not installed."}}, 503)
    try:
        if request.method == "PUT":
            body = await request.json()
            profile_id = str(body.get("profile_id") or "")
            if not profile_id:
                raise KnowledgeServiceError("invalid_request", "Choose an embedding model.")
            value = await service.select_embedding_profile(profile_id)
        else:
            value = await service.embedding_configuration()
        return _json(value)
    except KnowledgeServiceError as exc:
        return _knowledge_error(exc)
    except (TypeError, ValueError):
        return _json({"error": {"code": "invalid_request", "message": "Invalid embedding model selection."}}, 422)


async def knowledge_embedding_apply(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _knowledge_service(request)
    if service is None:
        return _json({"error": {"code": "knowledge_disabled", "message": "Knowledge is not installed."}}, 503)
    try:
        configuration, jobs = await service.apply_pending_embedding_profile()
        return _json({
            **configuration,
            "jobs": [_knowledge_job_payload(item) for item in jobs],
        }, 202 if configuration.get("applying") else 200)
    except KnowledgeServiceError as exc:
        return _knowledge_error(exc)


async def health(_request: Request) -> JSONResponse:
    gateway = _request.app.state.gateway
    registry = gateway.application.plugin_registry
    values = await registry.health() if registry is not None else ()
    status = "ok" if all(item.status in {"ready", "degraded", "stopped"} for _, item in values) else "degraded"
    return _json({"status": status, "service": "fleetops-webui"})


async def bootstrap(request: Request) -> JSONResponse:
    if not is_local_origin(request.headers.get("origin")):
        return _reject_auth()
    gateway = request.app.state.gateway
    issued = gateway.tokens.issue()
    registry = gateway.application.model_runtime_registry
    profiles = [_model_profile_payload(item) for item in (registry.profiles if registry is not None else gateway.application.model_profiles)]
    default_profile = next((item for item in profiles if item["is_default"]), None)
    model_capabilities = (
        registry[default_profile["profile_id"]].capabilities
        if registry is not None and default_profile is not None and default_profile["profile_id"] in registry
        else gateway.application.runtime.model_capabilities
    )
    capabilities = {
        **WEBUI_CAPABILITIES,
        "attachments": model_capabilities.attachments,
        "model_selection": bool(profiles),
    }
    plugin_registry = gateway.application.plugin_registry
    if plugin_registry is not None:
        await plugin_registry.health()
        plugins = [item.as_dict() for item in plugin_registry.inventory()]
    else:
        plugins = []
    return _json(
        {
            "token": issued.value,
            "expires_at": issued.expires_at.isoformat(),
            "ws_path": "/webui/ws",
            "actor_id": gateway.actor_id,
            "environment_id": gateway.environment_id,
            "model_display_name": default_profile["label"] if default_profile else "Configure a model",
            "current_model": default_profile,
            "model_profiles": profiles,
            "limits": {"message_chars": 64_000, "frame_bytes": gateway.max_frame_bytes},
            "attachment_limits": {
                "max_count": gateway.application.attachments.settings.max_count,
                "max_file_bytes": gateway.application.attachments.settings.max_file_bytes,
                "max_total_bytes": gateway.application.attachments.settings.max_total_bytes,
                "staging_ttl_seconds": gateway.application.attachments.settings.staging_ttl_seconds,
            },
            "capabilities": capabilities,
            "plugins": plugins,
            "model_capabilities": {
                "attachments": model_capabilities.attachments,
                "input": model_capabilities.input,
                "provider_file_api": model_capabilities.provider_file_api,
                "accepted_mime_types": list(model_capabilities.accepted_mime_types),
                "attachment_transports": list(model_capabilities.attachment_transports),
            },
        }
    )


async def sessions(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    gateway = request.app.state.gateway
    values = await gateway.application.sessions.list_sessions(actor_id=gateway.actor_id)
    projects_by_id = {
        item.project_id: item
        for item in await gateway.application.session_store.list_projects(gateway.actor_id)
    }
    results = []
    for item in values:
        if item.status is SessionStatus.CLOSED:
            continue
        try:
            results.append(
                await gateway.application.sessions.read_session_history(
                    session_id=item.session_id,
                    actor_id=gateway.actor_id,
                )
            )
        except SessionServiceError as exc:
            # A session can close after list_sessions() returns. Closed sessions
            # are deleted from the WebUI's perspective, so omit that race too.
            if exc.code is SessionErrorCode.CLOSED:
                continue
            raise
    payloads = []
    for item in results:
        payload = session_display_payload(item)
        project = projects_by_id.get(item.metadata.project_id)
        if project is not None:
            payload["project_display_name"] = project.display_name
            payload["project_status"] = project.status.value
        payloads.append(payload)
    return _json({"sessions": payloads})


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
        result = await gateway.application.sessions.read_session_history(
            session_id=request.path_params["session_id"], actor_id=gateway.actor_id
        )
    except SessionServiceError as exc:
        return _service_error(exc)
    payload = thread_payload(result, limit=limit, before=before)
    project_id = result.metadata.project_id
    if project_id:
        project = await gateway.application.session_store.get_project(project_id)
        if project is not None and project.actor_id == gateway.actor_id:
            payload["session"]["project_display_name"] = project.display_name
            payload["session"]["project_status"] = project.status.value
    return _json(payload)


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
            "controls": {
                "workspace": True,
                "server_scope": True,
                "mode": True,
            },
        }
    )


async def managed_hosts(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _managed_hosts(request)
    if service is None:
        return _json({"error": {"code": "unavailable", "message": "Managed servers are unavailable"}}, 503)
    try:
        if request.method == "GET":
            return _json({"hosts": [item.model_dump(mode="json") for item in await service.list_hosts()]})
        result = await service.create_host(ManagedHostCreateRequest.model_validate(await request.json()))
        return _json(result.model_dump(mode="json"), 201)
    except ManagedHostServiceError as exc:
        return _managed_host_error(exc)
    except (ValidationError, TypeError, ValueError):
        return _json({"error": {"code": "invalid_request", "message": "Invalid managed server request"}}, 422)


async def managed_host_mutation(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _managed_hosts(request)
    if service is None:
        return _json({"error": {"code": "unavailable", "message": "Managed servers are unavailable"}}, 503)
    machine_id = request.path_params["machine_id"]
    try:
        body = await request.json()
        if request.url.path.endswith("/trust"):
            result = await service.trust_host_key(machine_id, HostKeyTrustRequest.model_validate(body))
        elif request.url.path.endswith("/test"):
            started = time.monotonic()
            try:
                observed = await request.app.state.gateway.application.remote.probe(
                    await service.probe_spec(machine_id)
                )
            except RemoteAccessError as exc:
                code = (
                    Phase10ApiErrorCode.AUTHENTICATION_FAILED
                    if exc.code == "ssh_authentication_failed"
                    else Phase10ApiErrorCode.CONNECTION_TIMEOUT
                    if exc.code == "remote_timeout"
                    else Phase10ApiErrorCode.TRANSPORT_FAILED
                )
                result = await service.record_connection_test(
                    machine_id, reachability=HostReachability.UNREACHABLE,
                    observed_key=None, latency_ms=None, safe_error_code=code,
                )
            else:
                result = await service.record_connection_test(
                    machine_id, reachability=HostReachability.REACHABLE,
                    observed_key=observed,
                    latency_ms=max(0, int((time.monotonic() - started) * 1000)),
                )
        elif request.url.path.endswith("/disconnect"):
            host = await service.host(machine_id)
            expected = int(body.get("expected_revision", 0))
            if host.revision != expected:
                raise ManagedHostServiceError(
                    Phase10ApiErrorCode.STALE_REVISION, "Managed server revision is stale"
                )
            await request.app.state.gateway.application.remote.disconnect(machine_id)
            return _json({"disconnected": True, "machine_id": machine_id})
        else:
            if "archived" in body:
                if set(body) != {"expected_revision", "archived"}:
                    raise ValueError("archive request cannot contain server configuration")
                result = await service.set_archived(
                    machine_id, expected_revision=int(body.get("expected_revision", 0)),
                    archived=bool(body.get("archived", True)),
                )
            else:
                result = await service.update_host(
                    machine_id, ManagedHostUpdateRequest.model_validate(body)
                )
            await request.app.state.gateway.application.remote.disconnect(machine_id)
    except ManagedHostServiceError as exc:
        return _managed_host_error(exc)
    except (ValidationError, TypeError, ValueError):
        return _json({"error": {"code": "invalid_request", "message": "Invalid managed server request"}}, 422)
    return _json(result.model_dump(mode="json"))


async def server_groups(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _managed_hosts(request)
    if service is None:
        return _json({"error": {"code": "unavailable", "message": "Managed servers are unavailable"}}, 503)
    try:
        if request.method == "GET":
            group_id = request.path_params.get("group_id")
            if group_id:
                payload = (await service.group_summary(group_id)).model_dump(mode="json")
                payload["machine_ids"] = list(await service.group_members(group_id))
                return _json(payload)
            return _json({"groups": [item.model_dump(mode="json") for item in await service.list_groups()]})
        body = await request.json()
        group_id = request.path_params.get("group_id")
        if request.method == "DELETE":
            if not group_id:
                raise ValueError("server group ID is required")
            preserved = await service.delete_group(
                group_id, HostGroupDeleteRequest.model_validate(body)
            )
            return _json({
                "deleted": True,
                "group_id": group_id,
                "preserved_project_snapshot_count": preserved,
            })
        result = (
            await service.update_group(group_id, HostGroupUpdateRequest.model_validate(body))
            if group_id else await service.create_group(HostGroupCreateRequest.model_validate(body))
        )
        return _json(result.model_dump(mode="json"), 201 if request.method == "POST" else 200)
    except ManagedHostServiceError as exc:
        return _managed_host_error(exc)
    except (ValidationError, TypeError, ValueError):
        return _json({"error": {"code": "invalid_request", "message": "Invalid server group request"}}, 422)


async def project_server_scope(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _managed_hosts(request)
    gateway = request.app.state.gateway
    if service is None:
        return _json({"error": {"code": "unavailable", "message": "Managed servers are unavailable"}}, 503)
    project_id = request.path_params["project_id"]
    project = await gateway.application.session_store.get_project(project_id)
    if project is None or project.actor_id != gateway.actor_id:
        return _json({"error": {"code": "project_not_found", "message": "Project was not found"}}, 404)
    if request.method == "GET":
        return _json(await _project_scope_payload(service, project_id))
    try:
        result = await service.update_project_scope(
            project_id, ProjectServerScopeUpdateRequest.model_validate(await request.json())
        )
        return _json(await _project_scope_payload(service, project_id, snapshot=result))
    except ManagedHostServiceError as exc:
        return _managed_host_error(exc)
    except (ValidationError, TypeError, ValueError):
        return _json({"error": {"code": "invalid_request", "message": "Invalid project server scope"}}, 422)


async def project_server_scope_sync(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _managed_hosts(request)
    gateway = request.app.state.gateway
    if service is None:
        return _json({"error": {"code": "unavailable", "message": "Managed servers are unavailable"}}, 503)
    project_id = request.path_params["project_id"]
    project = await gateway.application.session_store.get_project(project_id)
    if project is None or project.actor_id != gateway.actor_id:
        return _json({"error": {"code": "project_not_found", "message": "Project was not found"}}, 404)
    try:
        preview = await service.project_scope_sync_preview(
            project_id,
            expected_revision=ProjectServerScopeSyncRequest.model_validate(
                await request.json()
            ).expected_revision,
        )
        return _json(preview.model_dump(mode="json"))
    except ManagedHostServiceError as exc:
        return _managed_host_error(exc)
    except (ValidationError, TypeError, ValueError):
        return _json({"error": {"code": "invalid_request", "message": "Invalid project scope sync request"}}, 422)


async def session_server_scope(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _managed_hosts(request)
    gateway = request.app.state.gateway
    if service is None:
        return _json({"error": {"code": "unavailable", "message": "Managed servers are unavailable"}}, 503)
    session_id = request.path_params["session_id"]
    try:
        metadata = await gateway.application.sessions.get_session(
            session_id=session_id, actor_id=gateway.actor_id
        )
        if request.method == "GET":
            return _json((await service.session_scope(session_id)).model_dump(mode="json"))
        desired = SessionServerScopeUpdateRequest.model_validate(await request.json())
        if desired.expected_revision != metadata.scope_revision:
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.STALE_REVISION, "Session server scope revision is stale"
            )
        updated = await gateway.application.sessions.set_server_scope(
            session_id=session_id, machine_ids=desired.enabled_machine_ids,
            actor_id=gateway.actor_id, expected_revision=metadata.revision,
        )
        scope = await service.session_scope(session_id)
        return _json({"scope": scope.model_dump(mode="json"), "session": updated.model_dump(mode="json")})
    except SessionServiceError as exc:
        return _service_error(exc)
    except ManagedHostServiceError as exc:
        return _managed_host_error(exc)
    except (ValidationError, TypeError, ValueError):
        return _json({"error": {"code": "invalid_request", "message": "Invalid session server scope"}}, 422)


async def session_server_disconnect(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _managed_hosts(request)
    gateway = request.app.state.gateway
    if service is None:
        return _json({"error": {"code": "unavailable", "message": "Managed servers are unavailable"}}, 503)
    session_id = request.path_params["session_id"]
    machine_id = request.path_params["machine_id"]
    try:
        await gateway.application.sessions.get_session(
            session_id=session_id, actor_id=gateway.actor_id
        )
        scope = await service.session_scope(session_id)
        if machine_id not in scope.machine_ids:
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.SESSION_SCOPE_DENIED,
                "Server is outside the Session scope",
            )
        await gateway.application.remote.disconnect(machine_id)
        return _json({"disconnected": True, "machine_id": machine_id})
    except SessionServiceError as exc:
        return _service_error(exc)
    except ManagedHostServiceError as exc:
        return _managed_host_error(exc)


async def _project_scope_payload(service, project_id: str, *, snapshot=None) -> dict[str, object]:
    value = snapshot or await service.project_scope(project_id)
    payload = value.model_dump(mode="json")
    sources = await service.project_scope_sources(project_id)
    payload["sources"] = [
        {"kind": kind, "source_id": source_id, "source_revision": source_revision}
        for kind, source_id, source_revision in sources
    ]
    return payload


async def projects(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = request.app.state.gateway.application.projects
    if service is None:
        return _json({"projects": []})
    values = await service.list_projects(actor_id=request.app.state.gateway.actor_id)
    return _json({"projects": [_project_payload(item) for item in values]})


async def project_mutation(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = request.app.state.gateway.application.projects
    if service is None:
        return _json({"error": {"code": "unavailable", "message": "Projects are unavailable"}}, 503)
    try:
        body = await request.json()
        actor_id = request.app.state.gateway.actor_id
        project_id = request.path_params.get("project_id")
        if request.method == "POST" and project_id is None:
            result = await service.create_project(
                actor_id=actor_id,
                display_name=str(body.get("display_name", "")),
                workspace_root=str(body.get("workspace_root", "")),
            )
        elif request.method == "PATCH" and project_id is not None:
            revision = int(body.get("expected_revision", 0))
            if "archived" in body:
                result = await service.set_archived(
                    project_id=project_id, actor_id=actor_id,
                    archived=bool(body["archived"]), expected_revision=revision,
                )
            else:
                result = await service.rename_project(
                    project_id=project_id, actor_id=actor_id,
                    display_name=str(body.get("display_name", "")), expected_revision=revision,
                )
        elif request.method == "DELETE" and project_id is not None:
            result = await service.delete_project(
                project_id=project_id,
                actor_id=actor_id,
                expected_revision=int(body.get("expected_revision", 0)),
            )
            return _json({
                "deleted": True,
                "project_id": result.project_id,
                "deleted_session_count": len(result.deleted_session_ids),
            })
        else:
            return _json({"error": {"code": "invalid_request", "message": "Invalid project request"}}, 422)
    except ProjectServiceError as exc:
        status = 404 if exc.code == "project_not_found" else 409 if exc.code in {"stale_revision", "project_busy"} else 422
        return _json({"error": {"code": exc.code, "message": exc.safe_message}}, status)
    except (TypeError, ValueError):
        return _json({"error": {"code": "invalid_request", "message": "Invalid project request"}}, 422)
    return _json(_project_payload(result), 201 if request.method == "POST" else 200)


async def create_project_session(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    try:
        body = await request.json()
        metadata = await request.app.state.gateway.application.sessions.create_session(
            actor_id=request.app.state.gateway.actor_id,
            environment_id=request.app.state.gateway.environment_id,
            project_id=request.path_params["project_id"],
            mode=SessionMode(body.get("mode", "approval_required")),
            model_id=body.get("model_id"),
        )
    except SessionServiceError as exc:
        return _service_error(exc)
    except (TypeError, ValueError):
        return _json({"error": {"code": "invalid_request", "message": "Invalid session request"}}, 422)
    return _json(metadata.model_dump(mode="json"), 201)


async def model_providers(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _model_configuration(request)
    if service is None:
        return _json({"error": {"code": "model_configuration_unavailable", "message": "Model configuration is unavailable"}}, 503)
    try:
        if request.method == "GET":
            return _json(await service.provider_catalog())
        return _json(await service.create_provider(await request.json()), 201)
    except ModelConfigurationError as exc:
        return _model_configuration_error(exc)
    except (TypeError, ValueError):
        return _json({"error": {"code": "invalid_request", "message": "Invalid model provider request"}}, 422)


async def model_provider_mutation(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _model_configuration(request)
    if service is None:
        return _json({"error": {"code": "model_configuration_unavailable", "message": "Model configuration is unavailable"}}, 503)
    try:
        provider_id = request.path_params["provider_id"]
        body = await request.json()
        if request.method == "PATCH":
            return _json(await service.update_provider(provider_id, body))
        return _json(await service.archive_provider(provider_id, body))
    except ModelConfigurationError as exc:
        return _model_configuration_error(exc)
    except (TypeError, ValueError):
        return _json({"error": {"code": "invalid_request", "message": "Invalid model provider request"}}, 422)


async def model_provider_connection(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _model_configuration(request)
    if service is None:
        return _json({"error": {"code": "model_configuration_unavailable", "message": "Model configuration is unavailable"}}, 503)
    try:
        provider_id = request.path_params["provider_id"]
        body = await request.json()
        action = request.path_params["action"]
        if action == "test":
            return _json(await service.test(provider_id, body))
        if action == "discover-models":
            return _json(await service.discover(provider_id, body))
        return _json({"error": {"code": "invalid_request", "message": "Unknown model provider action"}}, 422)
    except ModelConfigurationError as exc:
        return _model_configuration_error(exc)
    except (TypeError, ValueError):
        return _json({"error": {"code": "invalid_request", "message": "Invalid model connection request"}}, 422)


async def model_provider_draft_connection(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _model_configuration(request)
    if service is None:
        return _json({"error": {"code": "model_configuration_unavailable", "message": "Model configuration is unavailable"}}, 503)
    try:
        body = await request.json()
        action = request.path_params["action"]
        if action == "test":
            return _json(await service.test_draft(body))
        if action == "discover-models":
            return _json(await service.discover_draft(body))
        return _json({"error": {"code": "invalid_request", "message": "Unknown model provider action"}}, 422)
    except ModelConfigurationError as exc:
        return _model_configuration_error(exc)
    except (TypeError, ValueError):
        return _json({"error": {"code": "invalid_request", "message": "Invalid model connection request"}}, 422)


async def model_provider_configuration(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _model_configuration(request)
    if service is None:
        return _json({"error": {"code": "model_configuration_unavailable", "message": "Model configuration is unavailable"}}, 503)
    try:
        body = await request.json()
        provider_id = request.path_params.get("provider_id")
        return _json(
            await service.save_configuration(provider_id, body),
            201 if provider_id is None else 200,
        )
    except ModelConfigurationError as exc:
        return _model_configuration_error(exc)
    except (TypeError, ValueError):
        return _json({"error": {"code": "invalid_request", "message": "Invalid model configuration request"}}, 422)


async def model_profiles(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _model_configuration(request)
    if service is None:
        return _json({"error": {"code": "model_configuration_unavailable", "message": "Model configuration is unavailable"}}, 503)
    try:
        body = await request.json()
        if isinstance(body.get("models"), list):
            return _json(
                await service.create_profiles(request.path_params["provider_id"], body),
                201,
            )
        return _json(
            await service.create_profile(request.path_params["provider_id"], body),
            201,
        )
    except ModelConfigurationError as exc:
        return _model_configuration_error(exc)
    except (TypeError, ValueError):
        return _json({"error": {"code": "invalid_request", "message": "Invalid model profile request"}}, 422)


async def model_profile_mutation(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _model_configuration(request)
    if service is None:
        return _json({"error": {"code": "model_configuration_unavailable", "message": "Model configuration is unavailable"}}, 503)
    try:
        profile_id = request.path_params["profile_id"]
        body = await request.json()
        if request.method == "PATCH":
            return _json(await service.update_profile(profile_id, body))
        return _json(await service.archive_profile(profile_id, body))
    except ModelConfigurationError as exc:
        return _model_configuration_error(exc)
    except (TypeError, ValueError):
        return _json({"error": {"code": "invalid_request", "message": "Invalid model profile request"}}, 422)


async def model_directory(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _model_configuration(request)
    if service is None:
        return _json({"directory_revision": 0, "state": "unconfigured", "providers": [], "default_chat_profile_id": None})
    return _json(await service.directory())


async def model_configuration_state(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    service = _model_configuration(request)
    if service is None:
        return _json({"state": "unconfigured", "directory_revision": 0})
    return _json(await service.state())


def _project_payload(item) -> dict[str, object]:
    return {
        "project_id": item.project_id, "actor_id": item.actor_id,
        "display_name": item.display_name, "workspace_root": item.workspace_root,
        "status": item.status.value, "revision": item.revision,
        "created_at": item.created_at.isoformat(), "updated_at": item.updated_at.isoformat(),
    }


async def settings(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    gateway = request.app.state.gateway
    registry = gateway.application.model_runtime_registry
    profiles = [_model_profile_payload(item) for item in (registry.profiles if registry is not None else gateway.application.model_profiles)]
    default_profile = next((item for item in profiles if item["is_default"]), None)
    configuration = _model_configuration(request)
    configuration_state = await configuration.state() if configuration is not None else {
        "state": "ready" if default_profile else "unconfigured", "directory_revision": 0,
    }
    plugin_registry = gateway.application.plugin_registry
    if plugin_registry is not None:
        await plugin_registry.health()
        plugins = [item.as_dict() for item in plugin_registry.inventory()]
    else:
        plugins = []
    return _json(
        {
            "supported": True,
            "environment_id": gateway.environment_id,
            "model_id": default_profile["model_id"] if default_profile else None,
            "provider_id": default_profile["provider_id"] if default_profile else None,
            "provider_label": default_profile["provider_label"] if default_profile else None,
            "model_profiles": profiles,
            "model_configuration_state": configuration_state,
            "policy_version": gateway.application.runtime.policy_version,
            "default_workspace_root": str(gateway.application.default_workspace_root),
            "persistence": "sqlite",
            "local_only": True,
            "ssh_host_key_verified": False,
            "plugins": plugins,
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


async def session_info(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    gateway = request.app.state.gateway
    session_id = request.path_params["session_id"]
    try:
        result, storage, runs, interactions = await gateway.application.sessions.inspect_session(
            session_id=session_id, actor_id=gateway.actor_id
        )
    except SessionServiceError as exc:
        return _service_error(exc)
    latest = runs[-1] if runs else None
    managed_hosts = gateway.application.managed_hosts
    server_scope = (
        (await managed_hosts.session_scope(session_id)).model_dump(mode="json")
        if managed_hosts is not None else None
    )
    return _json({
        "session": session_display_payload(result),
        "storage": asdict(storage),
        "run_count": len(runs),
        "latest_run": (
            {
                "run_id": latest.run_id,
                "status": latest.status.value,
                "started_at": latest.started_at.isoformat(),
                "completed_at": latest.completed_at.isoformat() if latest.completed_at else None,
                "llm_calls": latest.llm_calls,
                "tool_calls": latest.tool_calls,
            }
            if latest else None
        ),
        "pending_interaction_count": sum(item.status.value == "pending" for item in interactions),
        "server_scope": server_scope,
    })


async def artifact_content(request: Request) -> Response:
    if not _authorized(request):
        return _reject_auth()
    gateway = request.app.state.gateway
    artifact_id = request.path_params["artifact_id"]
    try:
        metadata = await gateway.application.artifacts.metadata(artifact_id)
    except ValueError:
        return _json({"error": {"code": "invalid_artifact", "message": "Invalid artifact"}}, 404)
    if metadata is None:
        return _json({"error": {"code": "artifact_not_found", "message": "Artifact not found"}}, 404)
    try:
        await gateway.application.sessions.read_session_history(
            session_id=metadata.session_id, actor_id=gateway.actor_id
        )
    except SessionServiceError as exc:
        return _service_error(exc)
    if metadata.redaction_class.value == "sensitive":
        return _json({"error": {"code": "artifact_sensitive", "message": "Sensitive artifact content is locked"}}, 403)
    content = await gateway.application.artifacts.read(artifact_id)
    inline = metadata.media_type.startswith("text/") or metadata.media_type in {
        "application/json", "image/png", "image/jpeg", "image/webp", "image/gif"
    }
    extension = _artifact_extension(metadata.media_type)
    return Response(
        content,
        media_type=metadata.media_type,
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'{"inline" if inline else "attachment"}; filename="artifact-{artifact_id[:10]}.{extension}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


async def staged_attachment(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    gateway = request.app.state.gateway
    upload = None
    try:
        if request.method == "POST":
            idempotency_key = request.headers.get("idempotency-key", "")
            form = await request.form(max_files=1, max_fields=3)
            upload = form.get("file")
            draft_id = str(form.get("draft_id") or "")
            source = str(form.get("source") or "browser_dev")
            if upload is None or not hasattr(upload, "read"):
                raise AttachmentError("invalid_request")
            ref = await gateway.application.attachments.stage_upload(
                upload,
                actor_id=gateway.actor_id,
                draft_id=draft_id,
                source=source,
                declared_media_type=getattr(upload, "content_type", None),
                filename=str(getattr(upload, "filename", "") or ""),
                idempotency_key=idempotency_key,
            )
            payload = ref.to_payload()
            if ref.preview_available:
                payload["preview_url"] = f"/api/attachments/{ref.attachment_id}/preview"
            return _json(payload, 201)
        attachment_id = request.path_params.get("attachment_id", "")
        await gateway.application.attachments.release(attachment_id, actor_id=gateway.actor_id)
        return Response(status_code=204)
    except AttachmentError as exc:
        return _json({"error": {"code": exc.code, "message": str(exc)}}, exc.status)
    except (TypeError, ValueError, AssertionError):
        return _json({"error": {"code": "invalid_request", "message": "Attachment request is invalid"}}, 422)
    except Exception:
        return _json({"error": {"code": "invalid_request", "message": "Attachment request is invalid"}}, 422)
    finally:
        if upload is not None and hasattr(upload, "close"):
            await upload.close()


async def attachment_draft(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    gateway = request.app.state.gateway
    try:
        refs = await gateway.application.attachments.list_staged(
            actor_id=gateway.actor_id,
            draft_id=request.path_params["draft_id"],
        )
        return _json({"attachments": [ref.to_payload() for ref in refs]})
    except AttachmentError as exc:
        return _json({"error": {"code": exc.code, "message": str(exc)}}, exc.status)


async def attachment_ref(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    gateway = request.app.state.gateway
    try:
        record = await gateway.application.attachments.get(
            request.path_params["attachment_id"], actor_id=gateway.actor_id
        )
        ref = record.ref(
            preview_url=(
                f"/api/attachments/{record.attachment_id}/preview"
                if record.sniffed_media_type.startswith("image/") else None
            )
        )
        return _json(ref.to_payload())
    except AttachmentError as exc:
        return _json({"error": {"code": exc.code, "message": str(exc)}}, exc.status)


async def attachment_preview(request: Request) -> Response:
    if not _authorized(request):
        return _reject_auth()
    gateway = request.app.state.gateway
    try:
        record = await gateway.application.attachments.get(
            request.path_params["attachment_id"], actor_id=gateway.actor_id
        )
        content = await gateway.application.attachments.read_bytes(record)
    except AttachmentError as exc:
        return _json({"error": {"code": exc.code, "message": str(exc)}}, exc.status)
    inline = record.sniffed_media_type.startswith("image/")
    extension = record.display_name.rsplit(".", 1)[-1][:12] if "." in record.display_name else "bin"
    extension = "".join(char for char in extension if char.isalnum()) or "bin"
    return Response(
        content,
        media_type=record.sniffed_media_type,
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'{"inline" if inline else "attachment"}; filename="attachment-{record.attachment_id[-12:]}.{extension}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


async def commands(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    return _json(
        {
            "commands": [
                {
                    "command": "/new",
                    "title": "新建会话",
                    "description": "创建一个新的 FleetOps 会话",
                    "icon": "square-pen",
                    "lifecycle": "finalize_active_turn",
                    "acceptsArgs": False,
                },
                {
                    "command": "/stop",
                    "title": "停止当前运行",
                    "description": "取消当前 Session 正在执行的 Run",
                    "icon": "square",
                    "lifecycle": "stop_active_turn",
                    "acceptsArgs": False,
                },
                {
                    "command": "/compact",
                    "title": "压缩上下文",
                    "description": "将较早的会话内容写入结构化摘要，释放上下文空间",
                    "icon": "history",
                    "lifecycle": "side_channel",
                    "acceptsArgs": False,
                },
                {
                    "command": "/remember",
                    "title": "审查记忆",
                    "description": "从当前会话生成待确认的记忆候选",
                    "icon": "brain",
                    "argHint": "[关注点]",
                    "lifecycle": "side_channel",
                    "acceptsArgs": True,
                },
                {
                    "command": "/memory",
                    "title": "会话记忆开关",
                    "description": "为当前会话开启或关闭记忆检索和复盘",
                    "icon": "brain",
                    "argHint": "on|off",
                    "lifecycle": "side_channel",
                    "acceptsArgs": True,
                },
                {
                    "command": "/model",
                    "title": "切换模型",
                    "description": "搜索并切换当前会话的模型配置",
                    "icon": "brain",
                    "argHint": "<模型>",
                    "lifecycle": "side_channel",
                    "acceptsArgs": True,
                },
                {
                    "command": "/skill",
                    "title": "选择 Skill",
                    "description": "列出可用 Skill；输入名称继续筛选",
                    "icon": "brain",
                    "argHint": "<名称>",
                    "lifecycle": "side_channel",
                    "acceptsArgs": True,
                },
            ]
        }
    )


async def skills(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    gateway = request.app.state.gateway
    try:
        project_id = request.query_params.get("project_id")
        if project_id:
            project = await gateway.application.session_store.get_project(project_id)
            if project is None or project.actor_id != gateway.actor_id:
                return _json({"error": {"code": "project_not_found", "message": "Project was not found"}}, 404)
        values = await gateway.application.skills.list_skills(project_id)
    except SkillServiceError as exc:
        return _skill_error(exc)
    return _json({"skills": list(values)})


async def skill_detail(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    gateway = request.app.state.gateway
    try:
        project_id = request.query_params.get("project_id")
        if project_id:
            project = await gateway.application.session_store.get_project(project_id)
            if project is None or project.actor_id != gateway.actor_id:
                return _json({"error": {"code": "project_not_found", "message": "Project was not found"}}, 404)
        detail = await gateway.application.skills.skill_detail(
            request.path_params["skill_id"], project_id
        )
    except SkillServiceError as exc:
        return _skill_error(exc)
    if detail is None:
        return _json({"error": {"code": "selected_skill_invalid", "message": "Skill is unavailable"}}, 404)
    owned_project_ids = {
        item.project_id
        for item in await gateway.application.session_store.list_projects(gateway.actor_id)
    }
    detail["enablements"] = [
        item for item in detail["enablements"]
        if item["scope_kind"] == "global" or item.get("project_id") in owned_project_ids
    ]
    return _json(detail)


async def skill_import(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    gateway = request.app.state.gateway
    staged = await gateway.application.skills.begin_import()
    try:
        content_length = request.headers.get("content-length")
        if content_length is not None and int(content_length) > gateway.application.skills.limits.max_archive_bytes:
            await gateway.application.skills.reject_import(staged.import_id, "archive_too_large")
            raise SkillServiceError("archive_too_large", "Archive exceeds the configured size limit")
        payload = await request.body()
        result = await gateway.application.skills.preflight_import(
            import_id=staged.import_id,
            archive=payload,
            filename=request.headers.get("x-skill-filename", ""),
            content_type=request.headers.get("content-type"),
        )
    except (SkillServiceError, ValueError) as exc:
        if not isinstance(exc, SkillServiceError):
            exc = SkillServiceError("invalid_content_type", "Invalid import request")
        return _skill_error(exc)
    return _json(result, 201)


async def confirm_skill_import(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    try:
        result = await request.app.state.gateway.application.skills.confirm_import(
            request.path_params["import_id"]
        )
    except SkillServiceError as exc:
        return _skill_error(exc)
    return _json(result)


async def cancel_skill_import(request: Request) -> Response:
    if not _authorized(request):
        return _reject_auth()
    try:
        await request.app.state.gateway.application.skills.cancel_import(
            request.path_params["import_id"]
        )
    except SkillServiceError as exc:
        return _skill_error(exc)
    return Response(status_code=204)


async def replace_skill_enablements(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    try:
        body = await request.json()
        gateway = request.app.state.gateway
        global_setting = body.get("global_enablement")
        project_settings = body.get("project_enablements")
        if not isinstance(global_setting, dict) or not isinstance(project_settings, list):
            raise ValueError("enablement snapshot is required")
        global_enabled = global_setting.get("enabled")
        global_revision = global_setting.get("revision")
        if (
            not isinstance(global_enabled, bool)
            or not isinstance(global_revision, int)
            or isinstance(global_revision, bool)
            or global_revision < 0
        ):
            raise ValueError("global setting is invalid")
        owned_project_ids = {
            item.project_id
            for item in await gateway.application.session_store.list_projects(gateway.actor_id)
        }
        settings: list[tuple[str, bool, int]] = []
        setting_project_ids: set[str] = set()
        for item in project_settings:
            if not isinstance(item, dict):
                raise ValueError("project setting is invalid")
            project_id = item.get("project_id")
            enabled = item.get("enabled")
            revision = item.get("revision")
            if (
                not isinstance(project_id, str)
                or not isinstance(enabled, bool)
                or not isinstance(revision, int)
                or isinstance(revision, bool)
                or revision < 0
                or project_id in setting_project_ids
            ):
                raise ValueError("project setting is invalid")
            setting_project_ids.add(project_id)
            settings.append((project_id, enabled, revision))
        if setting_project_ids != owned_project_ids:
            # A project may have been created or removed since the dialog was
            # loaded.  Treat the submitted object as a stale snapshot rather
            # than accepting a partial global propagation.
            return _json({
                "error": {
                    "code": "stale_revision",
                    "message": "Project list changed; refresh and retry",
                },
            }, 409)
        updated = await gateway.application.skills.replace_enablements(
            request.path_params["skill_id"],
            global_enabled=global_enabled,
            global_revision=global_revision,
            project_enablements=tuple(settings),
            reason=body.get("reason"),
        )
        return _json({"skill_id": request.path_params["skill_id"], "enablements": list(updated)})
    except SkillServiceError as exc:
        return _skill_error(exc)
    except (AttributeError, TypeError, ValueError):
        return _json({"error": {"code": "scope_invalid", "message": "Invalid Skill enablement snapshot"}}, 422)


async def retire_skill(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    try:
        body = await request.json()
        result = await request.app.state.gateway.application.skills.retire(
            request.path_params["skill_id"],
            expected_revision=int(body.get("expected_revision")),
            reason=body.get("reason"),
        )
    except SkillServiceError as exc:
        return _skill_error(exc)
    except (TypeError, ValueError):
        return _json({"error": {"code": "stale_revision", "message": "Invalid retirement request"}}, 422)
    return _json(result)


async def delete_skill(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    try:
        body = await request.json()
        result = await request.app.state.gateway.application.skills.delete(
            request.path_params["skill_id"], expected_revision=int(body.get("expected_revision"))
        )
    except SkillServiceError as exc:
        return _skill_error(exc)
    except (TypeError, ValueError):
        return _json({"error": {"code": "stale_revision", "message": "Invalid Skill deletion request"}}, 422)
    return _json(result)


async def run_skills(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    gateway = request.app.state.gateway
    run = await gateway.application.session_store.get_run(request.path_params["run_id"])
    if run is None:
        return _json({"error": {"code": "run_not_found", "message": "Run was not found"}}, 404)
    try:
        await gateway.application.sessions.read_session_history(
            session_id=run.session_id, actor_id=gateway.actor_id
        )
    except SessionServiceError:
        return _json({"error": {"code": "run_not_found", "message": "Run was not found"}}, 404)
    return _json(await gateway.application.skills.run_history(run.run_id))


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


def _model_profile_payload(profile) -> dict[str, object]:
    return {
        "profile_id": profile.profile_id,
        "model_id": profile.model_id,
        "request_model_id": profile.request_model_id or profile.model_id,
        "provider_id": profile.provider_id,
        "provider_label": profile.provider_label,
        "label": profile.label,
        "is_default": profile.is_default,
    }


def _artifact_extension(media_type: str) -> str:
    return {
        "text/plain": "txt",
        "application/json": "json",
        "image/png": "png",
        "image/jpeg": "jpg",
        "image/webp": "webp",
        "image/gif": "gif",
    }.get(media_type, "bin")
