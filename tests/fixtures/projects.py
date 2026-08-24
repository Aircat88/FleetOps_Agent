"""Explicit project setup for Session tests.

Tests deliberately create the project before creating a Session, matching the
product contract rather than relying on an implicit workspace fallback.
"""

from __future__ import annotations

from pathlib import Path


async def create_project(application, *, actor_id: str, workspace_root: Path | None = None):
    root = (workspace_root or application.default_workspace_root).resolve()
    return await application.projects.create_project(
        actor_id=actor_id,
        display_name=root.name or "Test project",
        workspace_root=str(root),
    )
