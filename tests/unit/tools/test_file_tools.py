from __future__ import annotations

import pytest

from fleetops.application.ports.workspace import (
    WorkspaceBoundaryError,
    WorkspaceConflictError,
)
from fleetops.infrastructure.workspace.local_workspace import LocalWorkspace


@pytest.mark.asyncio
async def test_workspace_coding_flow_is_bounded_hash_guarded_and_searchable(tmp_path):
    workspace = LocalWorkspace(tmp_path / "workspace")
    created = await workspace.create(
        "src/app.py", "alpha\nbeta\ngamma\n", overwrite=False
    )
    first = await workspace.read(
        "src/app.py", offset=0, line_limit=2, byte_limit=256
    )
    second = await workspace.read(
        "src/app.py", offset=first.next_offset or 0, line_limit=2, byte_limit=256
    )
    matches = await workspace.search("beta", path_pattern="src/**/*.py")
    listed = await workspace.list("src/**/*.py")
    edited = await workspace.edit(
        "src/app.py", "beta", "delta", expected_hash=created.after_hash or ""
    )

    assert first.text == "alpha\nbeta\n"
    assert first.next_offset == 2
    assert first.truncated is True
    assert second.text == "gamma\n"
    assert matches[0].line == 2
    assert [item.path for item in listed] == ["src/app.py"]
    assert "-beta" in edited.diff and "+delta" in edited.diff

    with pytest.raises(WorkspaceConflictError):
        await workspace.edit(
            "src/app.py", "delta", "stale", expected_hash=created.after_hash or ""
        )
    with pytest.raises(WorkspaceBoundaryError):
        await workspace.read("../outside.txt")


@pytest.mark.asyncio
async def test_multi_file_patch_validates_every_hash_before_any_write(tmp_path):
    workspace = LocalWorkspace(tmp_path / "workspace")
    first = await workspace.create("one.txt", "one\n")
    await workspace.create("two.txt", "two\n")

    with pytest.raises(WorkspaceConflictError):
        await workspace.apply_patch(
            {
                "one.txt": (first.after_hash, "changed\n"),
                "two.txt": ("0" * 64, "must-not-change\n"),
            }
        )

    assert (tmp_path / "workspace" / "one.txt").read_text(encoding="utf-8") == "one\n"
    assert (tmp_path / "workspace" / "two.txt").read_text(encoding="utf-8") == "two\n"

    changes = await workspace.apply_patch(
        {
            "one.txt": (first.after_hash, None),
            "three.txt": (None, "three\n"),
        }
    )
    assert [item.operation for item in changes] == ["delete", "create"]
    assert not (tmp_path / "workspace" / "one.txt").exists()
    assert (tmp_path / "workspace" / "three.txt").read_text(encoding="utf-8") == "three\n"
