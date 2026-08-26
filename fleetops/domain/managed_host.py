"""Managed Linux SSH host records used by the Phase 10 product runtime."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import PurePosixPath

from fleetops.application.managed_host_contracts import (
    HostKeyFingerprint,
    HostKeyStatus,
    HostReachability,
    ManagedHostStatus,
)
from fleetops.domain.machine import CredentialRef


@dataclass(frozen=True, slots=True)
class ManagedHostRecord:
    machine_id: str
    display_name: str
    address: str
    port: int
    username: str
    working_directory: str
    role: str | None
    labels: tuple[str, ...]
    credential_ref: CredentialRef
    connect_timeout_seconds: float
    command_timeout_seconds: float
    status: ManagedHostStatus
    revision: int
    host_key_status: HostKeyStatus
    host_key: HostKeyFingerprint | None
    reachability: HostReachability
    last_checked_at: datetime | None
    safe_error_code: str | None
    created_at: datetime
    updated_at: datetime

    def __post_init__(self) -> None:
        if not all(
            isinstance(value, str) and value.strip()
            for value in (
                self.machine_id,
                self.display_name,
                self.address,
                self.username,
                self.working_directory,
            )
        ):
            raise ValueError("managed host identity fields must not be blank")
        if not 1 <= self.port <= 65535:
            raise ValueError("managed host port must be valid")
        if self.revision < 1:
            raise ValueError("managed host revision must be positive")
        if self.connect_timeout_seconds <= 0 or self.command_timeout_seconds <= 0:
            raise ValueError("managed host timeouts must be positive")
        path = PurePosixPath(self.working_directory)
        if not path.is_absolute() or ".." in path.parts or "\x00" in self.working_directory:
            raise ValueError("managed host working directory must be a normalized absolute POSIX path")
        if len(self.labels) != len(set(self.labels)):
            raise ValueError("managed host labels must be unique")
        for value in (self.created_at, self.updated_at, self.last_checked_at):
            if value is not None and (value.tzinfo is None or value.utcoffset() != timedelta(0)):
                raise ValueError("managed host timestamps must be UTC aware")
        if self.host_key_status is HostKeyStatus.TRUSTED and self.host_key is None:
            raise ValueError("trusted host requires a pinned host key")


@dataclass(frozen=True, slots=True)
class ManagedHostGroupRecord:
    group_id: str
    display_name: str
    machine_ids: tuple[str, ...]
    revision: int
    updated_at: datetime

    def __post_init__(self) -> None:
        if not self.group_id.strip() or not self.display_name.strip():
            raise ValueError("host group identity fields must not be blank")
        if self.revision < 1:
            raise ValueError("host group revision must be positive")
        if len(self.machine_ids) != len(set(self.machine_ids)):
            raise ValueError("host group members must be unique")


@dataclass(frozen=True, slots=True)
class ProjectServerScopeRecord:
    project_id: str
    revision: int
    machine_ids: tuple[str, ...]
    sources: tuple[tuple[str, str, int], ...]
    updated_at: datetime

    def __post_init__(self) -> None:
        if not self.project_id.strip() or self.revision < 1:
            raise ValueError("project scope identity is invalid")
        if len(self.machine_ids) != len(set(self.machine_ids)):
            raise ValueError("project scope members must be unique")


@dataclass(frozen=True, slots=True)
class SessionServerScopeRecord:
    session_id: str
    revision: int
    source_project_scope_revision: int
    machine_ids: tuple[str, ...]
    updated_at: datetime

    def __post_init__(self) -> None:
        if not self.session_id.strip() or self.revision < 1 or self.source_project_scope_revision < 1:
            raise ValueError("session scope identity is invalid")
        if len(self.machine_ids) != len(set(self.machine_ids)):
            raise ValueError("session scope members must be unique")
