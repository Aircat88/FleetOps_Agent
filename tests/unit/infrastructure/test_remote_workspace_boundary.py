from __future__ import annotations

from dataclasses import dataclass

import asyncssh
import pytest

from fleetops.application.ports.remote_access import RemoteAccessError
from fleetops.infrastructure.remote.asyncssh_adapter import _require_workspace_path


@dataclass
class _Attributes:
    type: int


class _Sftp:
    def __init__(self, entries: dict[str, int]) -> None:
        self._entries = entries

    async def lstat(self, path: str) -> _Attributes:
        if path not in self._entries:
            raise asyncssh.SFTPNoSuchFile("missing")
        return _Attributes(self._entries[path])

    async def realpath(self, path: str) -> str:
        return path


@pytest.mark.asyncio
async def test_workspace_path_rejects_symlink_component_before_sftp_follows_it():
    sftp = _Sftp({
        "/srv/app": asyncssh.FILEXFER_TYPE_DIRECTORY,
        "/srv/app/out": asyncssh.FILEXFER_TYPE_SYMLINK,
    })

    with pytest.raises(RemoteAccessError, match="symbolic links") as captured:
        await _require_workspace_path(
            sftp,
            "/srv/app",
            "/srv/app/out/passwd",
            allow_missing=False,
        )

    assert captured.value.code == "remote_workspace_symlink_denied"


@pytest.mark.asyncio
async def test_workspace_root_cannot_be_a_symlink():
    sftp = _Sftp({"/srv/app": asyncssh.FILEXFER_TYPE_SYMLINK})

    with pytest.raises(RemoteAccessError, match="root cannot be a symbolic link"):
        await _require_workspace_path(
            sftp,
            "/srv/app",
            "/srv/app/inside.txt",
            allow_missing=True,
        )
