from __future__ import annotations

from fnmatch import fnmatch

import pytest

from fleetops.application.managed_host_contracts import HostKeyFingerprint
from fleetops.application.ports.remote_access import (
    DispatchStatus, EffectStatus, MachineConnectionSpec, RemoteFileResult,
    RemoteAccessError, RemoteFileEntry,
)
from fleetops.domain.machine import CredentialRef
from fleetops.infrastructure.remote.remote_workspace import RemoteWorkspace
from fleetops.application.ports.workspace import WorkspaceConflictError, WorkspacePartialError


class FakeRemote:
    def __init__(self):
        self.files = {"/srv/app/a.py": b"answer = 1\n", "/srv/app/readme.txt": b"hello\n"}
        self.spec = MachineConnectionSpec(
            machine_id="app-01", address="127.0.0.1", port=22, username="ops",
            credential_ref=CredentialRef(ref="credential", version=1), config_revision=3,
            connect_timeout_seconds=10, command_timeout_seconds=30, working_directory="/srv/app",
            host_key=HostKeyFingerprint(algorithm="ssh-ed25519", fingerprint="SHA256:test"),
        )

    async def connection_spec(self, host_id):
        assert host_id == "app-01"
        return self.spec

    async def list_files(self, host_id, root_path, pattern, *, limit):
        values = []
        for path, content in sorted(self.files.items()):
            relative = path.removeprefix(root_path + "/")
            if relative and (pattern == "**/*" or fnmatch(relative, pattern)):
                values.append(RemoteFileEntry(path, False, len(content)))
        return tuple(values[:limit])

    async def read_file(self, host_id, root_path, remote_path, *, byte_limit):
        assert root_path == "/srv/app"
        if remote_path not in self.files:
            raise RemoteAccessError("remote_file_not_found", "not found", retryable=False)
        content = self.files[remote_path]
        if len(content) > byte_limit:
            raise ValueError("too large")
        return RemoteFileResult(host_id, remote_path, len(content), "hash", DispatchStatus.ACKNOWLEDGED, EffectStatus.SUCCEEDED, content=content)

    async def write_file(self, host_id, root_path, remote_path, content, *, expected_hash, require_absent):
        assert root_path == "/srv/app"
        previous = self.files.get(remote_path)
        if require_absent and previous is not None:
            raise RemoteAccessError("remote_file_exists", "exists", retryable=False)
        if expected_hash is not None:
            import hashlib
            if previous is None or hashlib.sha256(previous).hexdigest() != expected_hash:
                raise RemoteAccessError("remote_file_conflict", "changed", retryable=False)
        self.files[remote_path] = content
        return RemoteFileResult(host_id, remote_path, len(content), "hash", DispatchStatus.ACKNOWLEDGED, EffectStatus.SUCCEEDED)

    async def delete_file(self, host_id, root_path, remote_path, *, expected_hash):
        assert root_path == "/srv/app"
        import hashlib
        previous = self.files.get(remote_path)
        if previous is None or hashlib.sha256(previous).hexdigest() != expected_hash:
            raise RemoteAccessError("remote_file_conflict", "changed", retryable=False)
        del self.files[remote_path]
        return RemoteFileResult(host_id, remote_path, 0, expected_hash, DispatchStatus.ACKNOWLEDGED, EffectStatus.SUCCEEDED)


@pytest.mark.asyncio
async def test_remote_workspace_matches_local_file_semantics():
    remote = FakeRemote()
    workspace = RemoteWorkspace(remote, remote.spec, __import__("pathlib").PurePosixPath("/srv/app"))

    listing = await workspace.list()
    assert [item.path for item in listing] == ["a.py", "readme.txt"]
    read = await workspace.read("a.py")
    assert read.content_hash
    assert (await workspace.search("answer"))[0].path == "a.py"

    created = await workspace.create("deploy.sh", "#!/bin/bash\n")
    assert created.operation == "create"
    with pytest.raises(WorkspaceConflictError):
        await workspace.create("deploy.sh", "again")
    edited = await workspace.edit("a.py", "1", "2", expected_hash=read.content_hash)
    assert edited.after_hash and remote.files["/srv/app/a.py"] == b"answer = 2\n"
    changed = await workspace.apply_patch({
        "deploy.sh": (created.after_hash, None),
        "new.txt": (None, "new\n"),
    })
    assert {item.operation for item in changed} == {"create", "delete"}


@pytest.mark.asyncio
async def test_remote_workspace_rejects_conflicts_and_escape_paths():
    remote = FakeRemote()
    workspace = RemoteWorkspace(remote, remote.spec, __import__("pathlib").PurePosixPath("/srv/app"))
    with pytest.raises(ValueError):
        await workspace.read("../etc/passwd")
    with pytest.raises(WorkspaceConflictError):
        await workspace.edit("a.py", "1", "2", expected_hash="0" * 64)


@pytest.mark.asyncio
async def test_remote_workspace_patch_retains_completed_file_results_after_unknown_write():
    class UnknownSecondWriteRemote(FakeRemote):
        def __init__(self) -> None:
            super().__init__()
            self.write_count = 0

        async def write_file(self, host_id, root_path, remote_path, content, *, expected_hash, require_absent):
            self.write_count += 1
            if self.write_count == 2:
                return RemoteFileResult(
                    host_id,
                    remote_path,
                    len(content),
                    "hash",
                    DispatchStatus.UNKNOWN,
                    EffectStatus.UNKNOWN,
                    error_code="remote_file_write_unknown",
                )
            return await super().write_file(
                host_id,
                root_path,
                remote_path,
                content,
                expected_hash=expected_hash,
                require_absent=require_absent,
            )

    remote = UnknownSecondWriteRemote()
    workspace = RemoteWorkspace(remote, remote.spec, __import__("pathlib").PurePosixPath("/srv/app"))

    with pytest.raises(WorkspacePartialError) as captured:
        await workspace.apply_patch({
            "first.txt": (None, "first\n"),
            "second.txt": (None, "second\n"),
        })

    assert [item.path for item in captured.value.completed] == ["first.txt"]
    assert captured.value.incomplete_paths == ("second.txt",)
    assert captured.value.effect_unknown is True
    assert remote.files["/srv/app/first.txt"] == b"first\n"
