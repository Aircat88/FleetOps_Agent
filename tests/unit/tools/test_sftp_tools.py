from __future__ import annotations

import hashlib

import pytest

from fleetops.application.ports.remote_access import (
    DispatchStatus,
    EffectStatus,
    FileTransferResult,
)
from fleetops.infrastructure.workspace.local_workspace import LocalWorkspace
from fleetops.tools.builtin.sftp_download import SFTPDownloadInput, SFTPDownloadTool
from fleetops.tools.builtin.sftp_upload import SFTPUploadInput, SFTPUploadTool
from fleetops.tools.core.types import ToolExecutionContext, ToolStatus


class FakeTransferRemote:
    def __init__(self, download_content: bytes = b"remote\n") -> None:
        self.download_content = download_content
        self.uploads = []

    async def upload(self, host_id, remote_path, content, *, overwrite):
        self.uploads.append((host_id, remote_path, content, overwrite))
        return FileTransferResult(
            host_id,
            remote_path,
            len(content),
            hashlib.sha256(content).hexdigest(),
            DispatchStatus.ACKNOWLEDGED,
            EffectStatus.SUCCEEDED,
        )

    async def download(self, host_id, remote_path):
        content = self.download_content
        return FileTransferResult(
            host_id,
            remote_path,
            len(content),
            hashlib.sha256(content).hexdigest(),
            DispatchStatus.ACKNOWLEDGED,
            EffectStatus.SUCCEEDED,
            content=content,
        )


def _context(tmp_path) -> ToolExecutionContext:
    return ToolExecutionContext(
        run_id="run-1",
        actor_id="operator",
        environment_id="demo",
        target_ids=("app-01",),
        attempt=1,
        session_id="session-1",
        workspace_root=str(tmp_path / "workspace"),
    )


@pytest.mark.asyncio
async def test_sftp_upload_uses_previously_hashed_workspace_bytes(tmp_path):
    workspace = LocalWorkspace(tmp_path / "workspace")
    created = await workspace.create("payload.txt", "payload\n")
    remote = FakeTransferRemote()
    outcome = await SFTPUploadTool(workspace, remote).execute(
        SFTPUploadInput(
            target_ids=("app-01",),
            local_path="payload.txt",
            remote_path="/tmp/payload.txt",
            expected_local_hash=created.after_hash or "",
            overwrite=False,
        ),
        _context(tmp_path),
    )

    assert outcome.status is ToolStatus.SUCCESS
    assert remote.uploads == [
        ("app-01", "/tmp/payload.txt", b"payload\n", False)
    ]
    assert outcome.data["dispatch_status"] == "acknowledged"
    assert outcome.data["effect_status"] == "succeeded"
    assert outcome.verification is not None
    assert outcome.verification.disposition == "passed"


@pytest.mark.asyncio
async def test_sftp_download_checks_remote_hash_before_atomic_local_write(tmp_path):
    workspace = LocalWorkspace(tmp_path / "workspace")
    remote = FakeTransferRemote(b"downloaded\n")
    tool = SFTPDownloadTool(workspace, remote)

    with pytest.raises(ValueError, match="remote file hash"):
        await tool.execute(
            SFTPDownloadInput(
                target_ids=("app-01",),
                remote_path="/tmp/source.txt",
                local_path="downloads/source.txt",
                expected_remote_hash="0" * 64,
            ),
            _context(tmp_path),
        )
    assert not (tmp_path / "workspace" / "downloads" / "source.txt").exists()

    digest = hashlib.sha256(b"downloaded\n").hexdigest()
    outcome = await tool.execute(
        SFTPDownloadInput(
            target_ids=("app-01",),
            remote_path="/tmp/source.txt",
            local_path="downloads/source.txt",
            expected_remote_hash=digest,
        ),
        _context(tmp_path),
    )
    assert outcome.status is ToolStatus.SUCCESS
    assert outcome.verification is not None
    assert outcome.verification.disposition == "passed"
    assert (tmp_path / "workspace" / "downloads" / "source.txt").read_bytes() == b"downloaded\n"
