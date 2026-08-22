"""FleetOps WebUI REST handlers."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from fleetops.agents.fleetops.session_schemas import SessionErrorCode, SessionServiceError
from fleetops.agents.fleetops.session_store import SessionStatus
from fleetops.application.services.skill_service import SkillServiceError
from fleetops.infrastructure.attachments.service import AttachmentError
from fleetops.webui.auth import bearer_token, is_local_origin
from fleetops.webui.projections import session_display_payload, thread_payload


WEBUI_CAPABILITIES = {
    "attachments": True,
    "model_selection": False,
    "voice_transcription": False,
    "file_preview": False,
    "fork": False,
    "slash_commands": True,
    "guidance_queue": False,
    "workspace": True,
    "machine_scope": True,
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


def _skill_error(exc: SkillServiceError) -> JSONResponse:
    status = 409 if exc.code in {"stale_revision", "skill_enabled", "import_not_confirmable"} else 422
    if exc.code in {"import_not_found", "selected_skill_invalid"}:
        status = 404
    if exc.code == "import_expired":
        status = 410
    return _json({"error": {"code": exc.code, "message": exc.safe_message}}, status)


async def health(_request: Request) -> JSONResponse:
    return _json({"status": "ok", "service": "fleetops-webui"})


async def bootstrap(request: Request) -> JSONResponse:
    if not is_local_origin(request.headers.get("origin")):
        return _reject_auth()
    gateway = request.app.state.gateway
    issued = gateway.tokens.issue()
    profiles = [_model_profile_payload(item) for item in gateway.application.model_profiles]
    default_profile = next(item for item in profiles if item["is_default"])
    model_capabilities = gateway.application.runtime.model_capabilities
    capabilities = {
        **WEBUI_CAPABILITIES,
        "model_selection": len(profiles) > 1,
    }
    return _json(
        {
            "token": issued.value,
            "expires_at": issued.expires_at.isoformat(),
            "ws_path": "/webui/ws",
            "actor_id": gateway.actor_id,
            "environment_id": gateway.environment_id,
            "model_display_name": default_profile["label"],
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
    return _json({"sessions": [session_display_payload(item) for item in results]})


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
    profiles = [_model_profile_payload(item) for item in gateway.application.model_profiles]
    default_profile = next(item for item in profiles if item["is_default"])
    return _json(
        {
            "supported": True,
            "environment_id": gateway.environment_id,
            "model_id": default_profile["model_id"],
            "provider_id": default_profile["provider_id"],
            "provider_label": default_profile["provider_label"],
            "model_profiles": profiles,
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
        workspace_root = request.query_params.get("workspace_root")
        values = await gateway.application.skills.list_skills(workspace_root)
    except SkillServiceError as exc:
        return _skill_error(exc)
    return _json({"skills": list(values)})


async def skill_detail(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    gateway = request.app.state.gateway
    try:
        detail = await gateway.application.skills.skill_detail(
            request.path_params["skill_id"], request.query_params.get("workspace_root")
        )
    except SkillServiceError as exc:
        return _skill_error(exc)
    if detail is None:
        return _json({"error": {"code": "selected_skill_invalid", "message": "Skill is unavailable"}}, 404)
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


async def update_skill_enablement(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    try:
        body = await request.json()
        revision = await request.app.state.gateway.application.skills.set_enablement(
            request.path_params["skill_id"],
            scope_kind=str(body.get("scope_kind") or ""),
            workspace_root=body.get("workspace_root"),
            enabled=request.url.path.endswith("/enable"),
            expected_revision=int(body.get("expected_revision")),
            reason=body.get("reason"),
        )
    except SkillServiceError as exc:
        return _skill_error(exc)
    except (TypeError, ValueError):
        return _json({"error": {"code": "scope_invalid", "message": "Invalid Skill scope request"}}, 422)
    return _json({"skill_id": request.path_params["skill_id"], "revision": revision})


async def replace_skill_project_enablements(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _reject_auth()
    try:
        body = await request.json()
        enablements = await request.app.state.gateway.application.skills.replace_project_enablements(
            request.path_params["skill_id"],
            workspace_roots=body.get("workspace_roots"),
            expected_enablements=body.get("expected_enablements"),
            reason=body.get("reason"),
        )
    except SkillServiceError as exc:
        return _skill_error(exc)
    except (AttributeError, TypeError, ValueError):
        return _json({"error": {"code": "scope_invalid", "message": "Invalid Skill project request"}}, 422)
    return _json({"skill_id": request.path_params["skill_id"], "enablements": list(enablements)})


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
