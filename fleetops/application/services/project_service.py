"""Project lifecycle service. Directory identity is deliberately not unique."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from secrets import token_urlsafe

from fleetops.application.ports.project import ProjectStore, project_access_context
from fleetops.application.ports.artifact import ArtifactStore
from fleetops.domain.project import (
    ProjectAccessContext,
    ProjectDeletionResult,
    ProjectRecord,
    ProjectStatus,
)


class ProjectServiceError(ValueError):
    def __init__(self, code: str, message: str = "Project operation failed") -> None:
        self.code = code
        self.safe_message = message
        super().__init__(message)


class ProjectService:
    def __init__(
        self,
        store: ProjectStore,
        *,
        artifacts: ArtifactStore | None = None,
        sweep_attachment_blobs: Callable[[], Awaitable[int]] | None = None,
    ) -> None:
        self._store = store
        self._artifacts = artifacts
        self._sweep_attachment_blobs = sweep_attachment_blobs

    async def create_project(
        self, *, actor_id: str, display_name: str, workspace_root: str
    ) -> ProjectRecord:
        if not actor_id.strip() or not display_name.strip():
            raise ProjectServiceError("invalid_project", "Project identity is invalid")
        path = Path(workspace_root).expanduser().resolve()
        if not path.is_dir():
            raise ProjectServiceError("workspace_not_found", "Workspace directory was not found")
        now = datetime.now(timezone.utc)
        record = ProjectRecord(
            project_id=f"p-{token_urlsafe(18)}",
            actor_id=actor_id,
            display_name=display_name.strip(),
            workspace_root=str(path),
            status=ProjectStatus.ACTIVE,
            revision=1,
            created_at=now,
            updated_at=now,
        )
        await self._store.create_project(record)
        return record

    async def list_projects(self, *, actor_id: str) -> tuple[ProjectRecord, ...]:
        return await self._store.list_projects(actor_id)

    async def rename_project(
        self, *, project_id: str, actor_id: str, display_name: str, expected_revision: int
    ) -> ProjectRecord:
        record = await self._owned(project_id, actor_id)
        if not display_name.strip():
            raise ProjectServiceError("invalid_project", "Project name must not be blank")
        updated = replace(
            record, display_name=display_name.strip(), revision=record.revision + 1,
            updated_at=datetime.now(timezone.utc),
        )
        if not await self._store.compare_and_set_project(
            updated, expected_revision=expected_revision
        ):
            raise ProjectServiceError("stale_revision", "Project revision is stale")
        return updated

    async def set_archived(
        self, *, project_id: str, actor_id: str, archived: bool, expected_revision: int
    ) -> ProjectRecord:
        record = await self._owned(project_id, actor_id)
        updated = replace(
            record,
            status=ProjectStatus.ARCHIVED if archived else ProjectStatus.ACTIVE,
            revision=record.revision + 1,
            updated_at=datetime.now(timezone.utc),
        )
        if not await self._store.compare_and_set_project(
            updated, expected_revision=expected_revision
        ):
            raise ProjectServiceError("stale_revision", "Project revision is stale")
        return updated

    async def delete_project(
        self, *, project_id: str, actor_id: str, expected_revision: int
    ) -> ProjectDeletionResult:
        await self._owned(project_id, actor_id)
        try:
            deleted = await self._store.delete_project(
                project_id, actor_id=actor_id, expected_revision=expected_revision
            )
        except ValueError as exc:
            if str(exc) == "project_busy":
                raise ProjectServiceError(
                    "project_busy", "Stop the running project task before deleting it"
                ) from exc
            raise
        if deleted is None:
            raise ProjectServiceError("stale_revision", "Project revision is stale")
        if self._artifacts is not None:
            for session_id in deleted.deleted_session_ids:
                await self._artifacts.delete_session(session_id)
        if self._sweep_attachment_blobs is not None:
            await self._sweep_attachment_blobs()
        return deleted

    async def access_context(
        self, *, project_id: str, actor_id: str, session_id: str, environment_id: str
    ) -> ProjectAccessContext:
        project = await self._owned(project_id, actor_id)
        try:
            return project_access_context(
                project, session_id=session_id, environment_id=environment_id
            )
        except ValueError as exc:
            raise ProjectServiceError("project_archived", str(exc)) from exc

    async def _owned(self, project_id: str, actor_id: str) -> ProjectRecord:
        record = await self._store.get_project(project_id)
        if record is None:
            raise ProjectServiceError("project_not_found", "Project was not found")
        if record.actor_id != actor_id:
            raise ProjectServiceError("project_not_found", "Project was not found")
        return record
