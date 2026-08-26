"""Phase 10 Docker acceptance: managed assets through pinned direct SSH only."""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from fleetops.application.managed_host_contracts import (
    HostGroupCreateRequest,
    HostKeyTrustRequest,
    HostReachability,
    ManagedHostCreateRequest,
    ProjectServerScopeSource,
    ProjectServerScopeUpdateRequest,
    ScopeSourceKind,
)
from fleetops.application.ports.credential_store import CredentialKind
from fleetops.application.ports.remote_access import RemoteCommand
from fleetops.application.services.managed_host_service import ManagedHostService
from fleetops.application.services.remote_execution_service import (
    RemoteExecutionRequest, RemoteExecutionService,
)
from fleetops.domain.project import ProjectRecord, ProjectStatus
from fleetops.infrastructure.credentials.file_store import FileCredentialStore
from fleetops.infrastructure.remote.asyncssh_adapter import AsyncSSHRemoteAccess
from fleetops.infrastructure.session.sqlite import SQLiteSessionStore
from fleetops.tools.builtin.remote_execute import RemoteVerificationCommand


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("FLEETOPS_RUN_SSH_INTEGRATION") != "1",
        reason="set FLEETOPS_RUN_SSH_INTEGRATION=1 with infra/demo Docker fixture running",
    ),
]


_DEMO_HOSTS = (
    ("gateway-01", 2221, "gateway"),
    ("app-01", 2222, "application"),
    ("app-02", 2223, "application"),
    ("data-01", 2224, "data"),
)


@pytest.mark.asyncio
async def test_four_docker_hosts_use_managed_assets_scopes_and_pinned_ssh(tmp_path: Path):
    """No inventory or product credential file participates in this acceptance path."""

    store = SQLiteSessionStore(tmp_path / "sessions.sqlite3")
    await store.initialize()
    credentials = FileCredentialStore(tmp_path / "fixture-only-credentials.json")
    key_path = Path(".fleetops/demo/keys/id_ed25519").resolve()
    assert key_path.is_file(), "run the demo key bootstrap before the integration suite"
    service = ManagedHostService(store, credentials)
    remote = AsyncSSHRemoteAccess(service, credentials, max_concurrent_hosts=4)
    try:
        hosts = []
        for display_name, port, role in _DEMO_HOSTS:
            host = await service.create_host(ManagedHostCreateRequest(
                display_name=display_name, address="127.0.0.1", port=port,
                username="fleetops", working_directory="/home/fleetops", role=role,
                labels=("docker", role),
                credential={"kind": CredentialKind.PRIVATE_KEY, "secret": str(key_path)},
            ))
            observed = await remote.probe(await service.probe_spec(host.machine_id))
            await service.record_connection_test(
                host.machine_id, reachability=HostReachability.REACHABLE,
                observed_key=observed, latency_ms=0,
            )
            hosts.append(await service.trust_host_key(
                host.machine_id,
                HostKeyTrustRequest(expected_revision=2, fingerprint=observed),
            ))

        now = datetime.now(timezone.utc)
        project_root = tmp_path / "workspace"
        project_root.mkdir()
        await store.create_project(ProjectRecord(
            project_id="p-phase10-docker", actor_id="fixture", display_name="Docker fixture",
            workspace_root=str(project_root), status=ProjectStatus.ACTIVE, revision=1,
            created_at=now, updated_at=now,
        ))
        group = await service.create_group(HostGroupCreateRequest(
            display_name="Docker fleet", machine_ids=tuple(item.machine_id for item in hosts),
        ))
        scope = await service.update_project_scope(
            "p-phase10-docker",
            ProjectServerScopeUpdateRequest(
                expected_revision=1,
                sources=(ProjectServerScopeSource(
                    kind=ScopeSourceKind.GROUP, source_id=group.group_id,
                    source_revision=group.revision,
                ),),
            ),
        )
        frozen = await service.freeze_session_scope("s-phase10-docker", "p-phase10-docker")
        assert frozen.machine_ids == scope.machine_ids == tuple(item.machine_id for item in hosts)

        results = await asyncio.gather(*(
            remote.run(host.machine_id, RemoteCommand("hostname", ("cat", "/etc/hostname")))
            for host in hosts
        ))
        assert {result.stdout.strip() for result in results} == {item[0] for item in _DEMO_HOSTS}
        assert all(result.exit_status == 0 for result in results)

        command_results = await RemoteExecutionService(remote).execute(
            RemoteExecutionRequest(
                target_ids=(hosts[1].machine_id, hosts[2].machine_id),
                command="printf 'phase10-3\\n' > phase10-3-remote-execute.txt",
                working_directory="/home/fleetops",
                timeout_seconds=30,
                verification_commands=(RemoteVerificationCommand(
                    command_id="written",
                    argv=("test", "-s", "/home/fleetops/phase10-3-remote-execute.txt"),
                ),),
            )
        )
        assert [item["target_id"] for item in command_results] == [
            hosts[1].machine_id, hosts[2].machine_id,
        ]
        assert all(item["effect_status"] == "succeeded" for item in command_results)
        assert all(item["verifications"][0]["status"] == "passed" for item in command_results)
    finally:
        await remote.close()
        await store.close()
