"""Workspace confinement checks over already parsed local command facts."""

from __future__ import annotations

import os

from fleetops.application.ports.local_execution import FrozenLocalExecution


def evaluate_normalized_local_permission(
    execution: FrozenLocalExecution, workspace_root: str
) -> str:
    if not execution.canonical_cwd or not workspace_root:
        return "require_approval"
    if not _is_within_workspace(execution.canonical_cwd, workspace_root):
        return "require_approval"
    if any(
        not _is_within_workspace(item.resolved_path, workspace_root)
        for item in execution.analysis.path_references
    ):
        return "require_approval"
    return "allow"


def resolve_workspace_working_directory(
    working_directory: str, workspace_root: str
) -> str:
    expanded = os.path.expandvars(os.path.expanduser(working_directory.strip()))
    if not os.path.isabs(expanded):
        expanded = os.path.join(workspace_root, expanded)
    return os.path.realpath(os.path.normpath(expanded))


def _is_within_workspace(resolved: str, workspace_root: str) -> bool:
    candidate = os.path.normcase(os.path.realpath(resolved))
    workspace = os.path.normcase(os.path.realpath(workspace_root))
    try:
        return os.path.commonpath((candidate, workspace)) == workspace
    except ValueError:
        return False
