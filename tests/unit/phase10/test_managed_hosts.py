from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from fleetops.application.managed_host_contracts import (
    HostKeyFingerprint,
    HostKeyStatus,
    HostKeyTrustRequest,
    HostReachability,
    ManagedHostCreateRequest,
    ManagedHostUpdateRequest,
    HostGroupCreateRequest,
    HostGroupDeleteRequest,
    HostGroupUpdateRequest,
    ProjectServerScopeSource,
    ProjectServerScopeUpdateRequest,
    ScopeSourceKind,
)
from fleetops.application.ports.credential_store import CredentialKind, ResolvedCredential
from fleetops.application.ports.remote_access import RemoteCommand
from fleetops.application.services.managed_host_service import ManagedHostService
from fleetops.domain.project import ProjectRecord, ProjectStatus
from fleetops.infrastructure.credentials.windows_secure_store import WindowsSecureCredentialStore
from fleetops.infrastructure.remote import asyncssh_adapter
from fleetops.infrastructure.remote.asyncssh_adapter import AsyncSSHRemoteAccess
from fleetops.infrastructure.session.sqlite import SQLiteSessionStore


class Credentials:
    def __init__(self) -> None:
        self.values: dict[tuple[str, int], ResolvedCredential] = {}

    async def put(self, ref, kind, secret, *, passphrase=None):
        version = max((item[1] for item in self.values if item[0] == ref), default=0) + 1
        credential = ResolvedCredential(kind, secret, passphrase)
        self.values[(ref, version)] = credential
        from fleetops.domain.machine import CredentialRef
        return CredentialRef(ref=ref, version=version)

    async def resolve(self, reference):
        return self.values[(reference.ref, reference.version)]

    async def remove(self, reference):
        self.values.pop((reference.ref, reference.version), None)


async def _host_service(tmp_path: Path) -> tuple[ManagedHostService, SQLiteSessionStore]:
    store = SQLiteSessionStore(tmp_path / "sessions.sqlite3")
    await store.initialize()
    return ManagedHostService(store, Credentials()), store


def _host_request() -> ManagedHostCreateRequest:
    return ManagedHostCreateRequest(
        display_name="Fixture API", address="127.0.0.1", username="ops",
        working_directory="/srv/api", role="api", labels=("fixture",),
        credential={"kind": "password", "secret": "never-in-sqlite"},
    )


@pytest.mark.asyncio
async def test_managed_host_secret_is_external_and_trusted_key_is_required(tmp_path: Path):
    service, store = await _host_service(tmp_path)
    created = await service.create_host(_host_request())
    raw = (tmp_path / "sessions.sqlite3").read_bytes()
    assert b"never-in-sqlite" not in raw
    with pytest.raises(ValueError, match="explicitly trusted"):
        await service.connection_spec(created.machine_id)

    observed = HostKeyFingerprint(algorithm="ssh-ed25519", fingerprint="SHA256:fixture")
    tested = await service.record_connection_test(
        created.machine_id, reachability=HostReachability.REACHABLE,
        observed_key=observed, latency_ms=4,
    )
    assert tested.host_key_status is HostKeyStatus.UNTRUSTED
    trusted = await service.trust_host_key(
        created.machine_id,
        HostKeyTrustRequest(expected_revision=2, fingerprint=observed),
    )
    assert trusted.host_key_status is HostKeyStatus.TRUSTED
    assert (await service.connection_spec(created.machine_id)).host_key == observed
    assert await store.get_managed_host(created.machine_id) is not None


@pytest.mark.asyncio
async def test_server_update_rotates_credential_and_invalidates_changed_endpoint_key(tmp_path: Path):
    service, _ = await _host_service(tmp_path)
    created = await service.create_host(_host_request())
    fingerprint = HostKeyFingerprint(algorithm="ssh-ed25519", fingerprint="SHA256:before")
    await service.record_connection_test(
        created.machine_id, reachability=HostReachability.REACHABLE,
        observed_key=fingerprint, latency_ms=1,
    )
    trusted = await service.trust_host_key(
        created.machine_id,
        HostKeyTrustRequest(expected_revision=2, fingerprint=fingerprint),
    )
    updated = await service.update_host(
        created.machine_id,
        ManagedHostUpdateRequest(
            expected_revision=trusted.revision, display_name="Fixture API v2",
            address="127.0.0.2", port=2222, username="ops",
            working_directory="/srv/api", role="api", labels=("fixture", "rotated"),
            credential={"kind": "password", "secret": "rotated-secret"},
        ),
    )
    assert updated.host_key_status is HostKeyStatus.UNTRUSTED
    assert updated.reachability is HostReachability.UNKNOWN
    with pytest.raises(ValueError, match="explicitly trusted"):
        await service.connection_spec(created.machine_id)
    stored = await service.host(created.machine_id)
    assert stored.credential_ref.ref.endswith(":credential:4")
    assert (await service._credentials.resolve(stored.credential_ref)).reveal() == "rotated-secret"


@pytest.mark.asyncio
async def test_project_scope_expands_registered_hosts_and_default_is_trusted_only(tmp_path: Path):
    service, store = await _host_service(tmp_path)
    created = await service.create_host(_host_request())
    source = ProjectServerScopeSource(
        kind=ScopeSourceKind.HOST, source_id=created.machine_id, source_revision=1,
    )
    project_id = "p-phase10"
    now = datetime.now(timezone.utc)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    await store.create_project(ProjectRecord(
        project_id=project_id, actor_id="fleetops-webui", display_name="Phase 10",
        workspace_root=str(workspace), status=ProjectStatus.ACTIVE, revision=1,
        created_at=now, updated_at=now,
    ))
    scope = await service.update_project_scope(
        project_id, ProjectServerScopeUpdateRequest(expected_revision=1, sources=(source,))
    )
    assert scope.machine_ids == (created.machine_id,)
    assert scope.machines[0].host_key_status is HostKeyStatus.UNTRUSTED


@pytest.mark.asyncio
async def test_group_sync_preview_and_delete_preserve_project_host_snapshot(tmp_path: Path):
    service, store = await _host_service(tmp_path)
    first = await service.create_host(_host_request())
    second = await service.create_host(ManagedHostCreateRequest(
        display_name="Fixture worker", address="127.0.0.2", username="ops",
        working_directory="/srv/worker", role="worker", labels=("fixture",),
        credential={"kind": "password", "secret": "never-in-sqlite"},
    ))
    group = await service.create_group(HostGroupCreateRequest(
        display_name="Fixture cluster", machine_ids=(first.machine_id,),
    ))
    project_id = "p-group-lifecycle"
    await store.create_project(ProjectRecord(
        project_id=project_id,
        actor_id="fixture",
        display_name="Group lifecycle",
        workspace_root=str(tmp_path),
        status=ProjectStatus.ACTIVE,
        revision=1,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    ))
    await service.update_project_scope(
        project_id,
        ProjectServerScopeUpdateRequest(
            expected_revision=1,
            sources=(ProjectServerScopeSource(
                kind=ScopeSourceKind.GROUP,
                source_id=group.group_id,
                source_revision=group.revision,
            ),),
        ),
    )
    updated_group = await service.update_group(
        group.group_id,
        HostGroupUpdateRequest(
            expected_revision=group.revision,
            display_name=group.display_name,
            machine_ids=(first.machine_id, second.machine_id),
        ),
    )
    preview = await service.project_scope_sync_preview(project_id, expected_revision=1)
    assert preview.added_machine_ids == (second.machine_id,)
    assert preview.sources[0].source_revision == updated_group.revision
    await service.update_project_scope(
        project_id,
        ProjectServerScopeUpdateRequest(expected_revision=preview.revision, sources=preview.sources),
    )

    assert await service.delete_group(
        group.group_id,
        request=HostGroupDeleteRequest(expected_revision=updated_group.revision),
    ) == 1
    scope = await service.project_scope(project_id)
    assert scope.machine_ids == (first.machine_id, second.machine_id)
    assert {kind for kind, _source_id, _revision in await service.project_scope_sources(project_id)} == {"host"}


@pytest.mark.asyncio
async def test_pinned_remote_connection_disables_agent_and_never_uses_known_hosts_none(tmp_path: Path):
    service, _ = await _host_service(tmp_path)
    created = await service.create_host(_host_request())
    key = HostKeyFingerprint(algorithm="ssh-ed25519", fingerprint="SHA256:pinned")
    await service.record_connection_test(
        created.machine_id, reachability=HostReachability.REACHABLE,
        observed_key=key, latency_ms=1,
    )
    await service.trust_host_key(
        created.machine_id, HostKeyTrustRequest(expected_revision=2, fingerprint=key)
    )
    calls: list[dict[str, object]] = []

    class Connection:
        def is_closed(self): return False
        async def run(self, *_args, **_kwargs):
            return SimpleNamespace(exit_status=0, stdout="ok", stderr="")
        def close(self): return None
        async def wait_closed(self): return None

    async def connect(*_args, **kwargs):
        calls.append(kwargs)
        return Connection()

    adapter = AsyncSSHRemoteAccess(service, service._credentials, max_concurrent_hosts=1, connector=connect)
    try:
        result = await adapter.run(created.machine_id, RemoteCommand("status", ("true",)))
    finally:
        await adapter.close()
    assert result.exit_status == 0
    assert calls[0]["known_hosts"] == ()
    assert calls[0]["agent_path"] is None
    assert calls[0]["agent_forwarding"] is False


@pytest.mark.asyncio
async def test_windows_secure_credential_store_encrypts_secret_at_rest(tmp_path: Path):
    store = WindowsSecureCredentialStore(tmp_path / "credentials")
    reference = await store.put("fixture", CredentialKind.PASSWORD, "dpapi-only-secret")
    assert (await store.resolve(reference)).reveal() == "dpapi-only-secret"
    assert b"dpapi-only-secret" not in next((tmp_path / "credentials").glob("*.dpapi")).read_bytes()


def test_private_key_text_is_imported_before_direct_ssh_connection(monkeypatch):
    imported: list[tuple[str, str | None]] = []

    def import_private_key(value: str, *, passphrase: str | None = None):
        imported.append((value, passphrase))
        return "parsed-key"

    monkeypatch.setattr(asyncssh_adapter.asyncssh, "import_private_key", import_private_key)
    authentication = asyncssh_adapter._ssh_authentication(
        ResolvedCredential(CredentialKind.PRIVATE_KEY, "-----BEGIN OPENSSH PRIVATE KEY-----", "phrase")
    )
    assert authentication == {"client_keys": ["parsed-key"]}
    assert imported == [("-----BEGIN OPENSSH PRIVATE KEY-----", "phrase")]
