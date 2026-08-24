"""Application ports for project identity and access."""

from __future__ import annotations

from typing import Protocol
from datetime import datetime

from fleetops.domain.project import (
    ProjectAccessContext,
    ProjectDeletionResult,
    ProjectRecord,
)


class ProjectStore(Protocol):
    async def create_project(self, record: ProjectRecord) -> None: ...
    async def get_project(self, project_id: str) -> ProjectRecord | None: ...
    async def list_projects(self, actor_id: str) -> tuple[ProjectRecord, ...]: ...
    async def compare_and_set_project(
        self, record: ProjectRecord, *, expected_revision: int
    ) -> bool: ...
    async def delete_project(
        self, project_id: str, *, actor_id: str, expected_revision: int
    ) -> ProjectDeletionResult | None: ...


class ProjectServicePort(Protocol):
    async def create_project(
        self, *, actor_id: str, display_name: str, workspace_root: str
    ) -> ProjectRecord: ...


def project_access_context(
    project: ProjectRecord, *, session_id: str, environment_id: str
) -> ProjectAccessContext:
    if project.status.value != "active":
        raise ValueError("archived project cannot create an execution context")
    return ProjectAccessContext(
        actor_id=project.actor_id,
        project_id=project.project_id,
        session_id=session_id,
        environment_id=environment_id,
        workspace_root=project.workspace_root,
        scope_revision=project.revision,
    )
