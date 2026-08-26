"""One location schema and resolver for every workspace file Tool."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from fleetops.application.ports.workspace import FileChange, RemoteWorkspaceResolver, WorkspacePort
from fleetops.application.services.prepared_action_service import ActionPreview
from fleetops.application.services.prepared_action_service import (
    RemoteHostExecutionSnapshot, RemoteWorkspaceExecutionSnapshot,
)
from fleetops.tools.core.types import ToolExecutionContext, ToolPrepareContext


class LocalWorkspaceLocation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["local"] = "local"


class RemoteWorkspaceLocation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["remote"]
    machine_id: str = Field(min_length=1, max_length=128)
    root_path: str = Field(min_length=1, max_length=4096)

    @field_validator("root_path")
    @classmethod
    def absolute_posix_root(cls, value: str) -> str:
        path = PurePosixPath(value)
        if "\x00" in value or not path.is_absolute() or ".." in path.parts:
            raise ValueError("remote root_path must be an absolute normalized POSIX path")
        return path.as_posix()


WorkspaceLocation = Annotated[
    LocalWorkspaceLocation | RemoteWorkspaceLocation,
    Field(discriminator="kind"),
]


async def resolve_workspace(
    location: WorkspaceLocation,
    context: ToolExecutionContext,
    local_workspace: WorkspacePort,
    remote_workspaces: RemoteWorkspaceResolver | None,
) -> WorkspacePort:
    if isinstance(location, LocalWorkspaceLocation):
        return local_workspace
    if remote_workspaces is None or context.session_id is None:
        raise PermissionError("Remote workspace access requires an active Session")
    workspace = await remote_workspaces.resolve(
        location.machine_id, location.root_path, context.session_id,
    )
    snapshot = context.execution_snapshot
    if isinstance(snapshot, RemoteWorkspaceExecutionSnapshot):
        if (
            snapshot.host.machine_id != workspace.machine_id
            or snapshot.root_path != location.root_path
            or snapshot.host.configuration_revision != workspace.configuration_revision
            or snapshot.host.host_key_fingerprint != workspace.host_key_fingerprint
        ):
            raise PermissionError("Remote workspace configuration changed after approval")
    return workspace


async def remote_workspace_snapshot(
    location: WorkspaceLocation,
    context: ToolPrepareContext,
    remote_workspaces: RemoteWorkspaceResolver | None,
) -> RemoteWorkspaceExecutionSnapshot | None:
    if isinstance(location, LocalWorkspaceLocation):
        return None
    if remote_workspaces is None:
        raise PermissionError("Remote workspace support is not configured")
    workspace = await resolve_workspace_for_prepare(
        location, context, None, remote_workspaces,
    )
    return RemoteWorkspaceExecutionSnapshot(
        host=RemoteHostExecutionSnapshot(
            machine_id=workspace.machine_id,
            configuration_revision=workspace.configuration_revision,
            host_key_fingerprint=workspace.host_key_fingerprint,
            working_directory=str(workspace.root),
        ),
        root_path=location.root_path,
    )


async def resolve_workspace_for_prepare(
    location: WorkspaceLocation,
    context: ToolPrepareContext,
    local_workspace: WorkspacePort | None,
    remote_workspaces: RemoteWorkspaceResolver | None,
) -> WorkspacePort:
    if isinstance(location, LocalWorkspaceLocation):
        if local_workspace is None:
            raise ValueError("Local workspace support is not configured")
        return local_workspace
    if remote_workspaces is None:
        raise PermissionError("Remote workspace support is not configured")
    return await remote_workspaces.resolve(
        location.machine_id, location.root_path, context.session_id,
    )


def preview_with_file_changes(
    operation, changes: tuple[FileChange, ...]
):
    details = dict(operation.preview.details)
    details["changes"] = [{
        "path": item.path,
        "operation": item.operation,
        "before_hash": item.before_hash,
        "after_hash": item.after_hash,
        "diff": item.diff,
    } for item in changes]
    return operation.model_copy(update={
        "preview": ActionPreview(
            kind=operation.preview.kind,
            summary=operation.preview.summary,
            details=details,
        ),
    })
