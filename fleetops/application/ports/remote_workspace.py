"""Remote workspace contracts kept separate from SSH transport details."""

from fleetops.application.ports.workspace import RemoteWorkspacePort, RemoteWorkspaceResolver

__all__ = ("RemoteWorkspacePort", "RemoteWorkspaceResolver")
