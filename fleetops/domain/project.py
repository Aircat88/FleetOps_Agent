"""Project identity and trusted access context domain contracts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path


class ProjectStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


@dataclass(frozen=True, slots=True)
class ProjectRecord:
    project_id: str
    actor_id: str
    display_name: str
    workspace_root: str
    status: ProjectStatus
    revision: int
    created_at: datetime
    updated_at: datetime

    def __post_init__(self) -> None:
        if not all(isinstance(value, str) and value.strip() for value in (
            self.project_id, self.actor_id, self.display_name, self.workspace_root,
        )):
            raise ValueError("project identity fields must not be blank")
        path = Path(self.workspace_root)
        if not path.is_absolute():
            raise ValueError("workspace_root must be absolute")
        if self.revision < 1:
            raise ValueError("project revision must be positive")
        for value in (self.created_at, self.updated_at):
            if value.tzinfo is None or value.utcoffset() != timedelta(0):
                raise ValueError("project timestamps must be UTC aware")


@dataclass(frozen=True, slots=True)
class ProjectDeletionResult:
    """Application records removed when a Project is forgotten locally."""

    project_id: str
    deleted_session_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ProjectAccessContext:
    """Host-authenticated scope passed to Services and Tools."""

    actor_id: str
    project_id: str
    session_id: str
    environment_id: str
    workspace_root: str
    scope_revision: int

    def __post_init__(self) -> None:
        if not all(isinstance(value, str) and value.strip() for value in (
            self.actor_id, self.project_id, self.session_id,
            self.environment_id, self.workspace_root,
        )):
            raise ValueError("project access identity fields must not be blank")
        if not Path(self.workspace_root).is_absolute():
            raise ValueError("workspace_root must be absolute")
        if self.scope_revision < 1:
            raise ValueError("scope_revision must be positive")
