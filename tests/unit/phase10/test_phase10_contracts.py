from __future__ import annotations

from datetime import datetime, timedelta, timezone
from dataclasses import replace
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from fleetops.agents.fleetops.active_runs import ActiveRunRegistry
from fleetops.agents.fleetops.permission import FleetOpsSessionToolAuthorizer
from fleetops.agents.fleetops.persistent_session_service import (
    PersistentFleetOpsSessionService,
)
from fleetops.agents.fleetops.session_schemas import (
    SessionErrorCode,
    SessionServiceError,
)
from fleetops.agents.fleetops.session_store import (
    SessionMode,
    SessionPhase,
    SessionRecord,
    SessionStatus,
    SessionUsage,
)
from fleetops.application.managed_host_contracts import (
    CredentialSubmission,
    HostKeyFingerprint,
    HostKeyStatus,
    HostKeyTrustRequest,
    HostReachability,
    HostGroupCreateRequest,
    ManagedHostCreateRequest,
    ManagedHostStatus,
    ManagedHostSummary,
    PHASE10_LEGACY_RUNTIME_REMOVALS,
    ProjectServerScopeSource,
    ProjectServerScopeUpdateRequest,
    RemoteScopeMachineSummary,
    ScopeSourceKind,
)
from fleetops.application.ports.credential_store import CredentialKind, ResolvedCredential
from fleetops.application.services.managed_host_service import ManagedHostService
from fleetops.domain.machine import CredentialRef
from fleetops.tools.core.types import SessionAuthorizationDecision
from fleetops.domain.project import ProjectRecord, ProjectStatus
from fleetops.infrastructure.persistence.file_artifact import FileArtifactStore
from fleetops.infrastructure.session import sqlite as sqlite_module
from fleetops.infrastructure.session.sqlite import SQLiteSessionStore


def _legacy_session(tmp_path: Path) -> SessionRecord:
    now = datetime.now(timezone.utc)
    return SessionRecord(
        session_id="legacy-session",
        actor_id="fleetops-console",
        environment_id="demo",
        agent_id="fleetops",
        agent_version="v1",
        workflow_id="fleetops.workflow",
        workflow_version="v1",
        prompt_version="v1",
        model_id="test-model",
        tool_names=(),
        policy_version="test-policy",
        status=SessionStatus.OPEN,
        phase=SessionPhase.DISCUSSION,
        mode=SessionMode.APPROVAL_REQUIRED,
        workspace_root=str(tmp_path),
        machine_scope=("legacy-host",),
        scope_revision=1,
        config_revision=1,
        revision=1,
        created_at=now,
        updated_at=now,
        expires_at=now + timedelta(minutes=30),
        project_id="project-legacy",
        usage=SessionUsage(),
    )


async def _create_legacy_project(store: SQLiteSessionStore, tmp_path: Path) -> None:
    now = datetime.now(timezone.utc)
    await store.create_project(ProjectRecord(
        project_id="project-legacy",
        actor_id="fleetops-console",
        display_name="Legacy project",
        workspace_root=str(tmp_path),
        status=ProjectStatus.ACTIVE,
        revision=1,
        created_at=now,
        updated_at=now,
    ))


@pytest.mark.asyncio
async def test_phase10_upgrade_backs_up_and_archives_legacy_sessions(tmp_path, monkeypatch):
    database = tmp_path / "sessions.sqlite3"
    monkeypatch.setattr(sqlite_module, "SCHEMA_VERSION", 19)
    legacy_store = SQLiteSessionStore(database)
    await legacy_store.initialize()
    await _create_legacy_project(legacy_store, tmp_path)
    await legacy_store.create_session(_legacy_session(tmp_path))

    monkeypatch.setattr(sqlite_module, "SCHEMA_VERSION", 20)
    upgraded_store = SQLiteSessionStore(database)
    await upgraded_store.initialize()

    upgraded = await upgraded_store.get_session("legacy-session")
    assert upgraded is not None
    assert upgraded.status is SessionStatus.HISTORICAL
    assert upgraded.machine_scope == ("legacy-host",)
    assert upgraded.revision == 2

    backups = tuple(tmp_path.glob("sessions.sqlite3.schema-v19.*.backup"))
    assert len(backups) == 1
    with sqlite3.connect(backups[0]) as backup:
        assert backup.execute("SELECT MAX(version) FROM schema_meta").fetchone()[0] == 19
        assert backup.execute(
            "SELECT status FROM sessions WHERE session_id='legacy-session'"
        ).fetchone()[0] == "open"


@pytest.mark.asyncio
async def test_historical_session_can_be_read_but_cannot_execute(tmp_path, monkeypatch):
    database = tmp_path / "sessions.sqlite3"
    monkeypatch.setattr(sqlite_module, "SCHEMA_VERSION", 19)
    legacy_store = SQLiteSessionStore(database)
    await legacy_store.initialize()
    await _create_legacy_project(legacy_store, tmp_path)
    await legacy_store.create_session(_legacy_session(tmp_path))

    monkeypatch.setattr(sqlite_module, "SCHEMA_VERSION", 20)
    store = SQLiteSessionStore(database)
    await store.initialize()
    sessions = PersistentFleetOpsSessionService(
        agent=object(),
        store=store,
        run_spec_factory=lambda _environment_id: None,
        context_factory=lambda *_args: None,
        default_workspace_root=tmp_path,
        artifacts=FileArtifactStore(tmp_path / "artifacts"),
        inventory=object(),
        active_runs=ActiveRunRegistry(),
    )

    history = await sessions.read_session_history(
        session_id="legacy-session", actor_id="fleetops-console"
    )
    assert history.metadata.status is SessionStatus.HISTORICAL

    with pytest.raises(SessionServiceError) as error:
        await sessions.submit_message(
            session_id="legacy-session",
            user_input="continue this work",
            actor_id="fleetops-console",
            expected_revision=history.metadata.revision,
        )
    assert error.value.code is SessionErrorCode.HISTORICAL

    decision = await FleetOpsSessionToolAuthorizer(store).authorize(
        SimpleNamespace(read_only=True),
        {},
        (),
        session_id="legacy-session",
        workspace_root=str(tmp_path),
        actor_id="fleetops-console",
        policy_version="test-policy",
    )
    assert decision is SessionAuthorizationDecision.DENY


def test_managed_host_responses_and_agent_scope_exclude_credentials():
    submitted = CredentialSubmission(
        kind=CredentialKind.PASSWORD,
        secret="not-for-response",
    )
    assert "not-for-response" not in repr(submitted)
    host = ManagedHostSummary(
        machine_id="host-01",
        display_name="API server",
        address="10.0.0.12",
        port=22,
        username="ops",
        working_directory="/srv/api",
        status=ManagedHostStatus.ACTIVE,
        revision=1,
        credential_configured=True,
        host_key_status=HostKeyStatus.TRUSTED,
        reachability=HostReachability.REACHABLE,
    )
    remote_scope = RemoteScopeMachineSummary(
        machine_id="host-01",
        display_name="API server",
        role="api",
        host_key_status=HostKeyStatus.TRUSTED,
        reachability=HostReachability.REACHABLE,
    )

    assert {"credential", "secret", "private_key_passphrase"}.isdisjoint(host.model_dump())
    assert {"address", "port", "username", "credential"}.isdisjoint(remote_scope.model_dump())


def test_managed_host_contract_rejects_uri_addresses_and_duplicate_scope_sources():
    with pytest.raises(ValidationError, match="bare host name or IP address"):
        ManagedHostCreateRequest(
            display_name="API server",
            address="ssh://ops@example.test",
            username="ops",
            working_directory="/srv/api",
            credential={"kind": "password", "secret": "write-only"},
        )

    source = ProjectServerScopeSource(
        kind=ScopeSourceKind.HOST,
        source_id="host-01",
        source_revision=1,
    )
    with pytest.raises(ValidationError, match="sources must be unique"):
        ProjectServerScopeUpdateRequest(expected_revision=1, sources=(source, source))

    with pytest.raises(ValidationError, match="host group members"):
        HostGroupCreateRequest(display_name="web", machine_ids=("host-01", "host-01"))


def test_phase10_removal_map_has_no_fallback_runtime():
    assert PHASE10_LEGACY_RUNTIME_REMOVALS
    assert {item.removal_policy for item in PHASE10_LEGACY_RUNTIME_REMOVALS} == {
        "delete_without_fallback"
    }


@pytest.mark.asyncio
async def test_project_scope_contraction_removes_active_session_targets_and_disconnects(tmp_path):
    class Credentials:
        async def put(self, reference, _kind, _secret, *, passphrase=None):
            del passphrase
            return CredentialRef(ref=reference, version=1)

        async def resolve(self, _reference):
            return ResolvedCredential(CredentialKind.PASSWORD, "test-only")

    store = SQLiteSessionStore(tmp_path / "sessions.sqlite3")
    await store.initialize()
    service = ManagedHostService(store, Credentials())
    project_id = "project-scope"
    now = datetime.now(timezone.utc)
    await store.create_project(ProjectRecord(
        project_id=project_id,
        actor_id="fleetops-console",
        display_name="Scope test",
        workspace_root=str(tmp_path),
        status=ProjectStatus.ACTIVE,
        revision=1,
        created_at=now,
        updated_at=now,
    ))

    async def create_trusted_host(name: str):
        host = await service.create_host(ManagedHostCreateRequest(
            display_name=name,
            address="127.0.0.1" if name == "removed" else "127.0.0.2",
            username="ops",
            working_directory="/srv/app",
            credential={"kind": "password", "secret": "test-only"},
        ))
        fingerprint = HostKeyFingerprint(
            algorithm="ssh-ed25519", fingerprint=f"SHA256:{name}"
        )
        await service.record_connection_test(
            host.machine_id,
            reachability=HostReachability.REACHABLE,
            observed_key=fingerprint,
            latency_ms=1,
        )
        return await service.trust_host_key(
            host.machine_id,
            HostKeyTrustRequest(expected_revision=2, fingerprint=fingerprint),
        )

    removed, retained = await create_trusted_host("removed"), await create_trusted_host("retained")
    sources = tuple(
        ProjectServerScopeSource(
            kind=ScopeSourceKind.HOST,
            source_id=host.machine_id,
            source_revision=host.revision,
        )
        for host in (removed, retained)
    )
    await service.update_project_scope(
        project_id, ProjectServerScopeUpdateRequest(expected_revision=1, sources=sources)
    )
    record = replace(
        _legacy_session(tmp_path),
        session_id="session-scope",
        project_id=project_id,
        machine_scope=(),
        scope_revision=1,
    )
    await store.create_session(record)
    await service.freeze_session_scope(record.session_id, project_id)
    disconnected: list[str] = []

    async def disconnect(machine_id: str) -> None:
        disconnected.append(machine_id)

    sessions = PersistentFleetOpsSessionService(
        agent=object(),
        store=store,
        run_spec_factory=lambda _environment_id: None,
        context_factory=lambda *_args: None,
        default_workspace_root=tmp_path,
        artifacts=FileArtifactStore(tmp_path / "artifacts"),
        managed_hosts=service,
        scope_disconnector=disconnect,
    )
    service.set_project_scope_change_handler(sessions)
    await service.update_project_scope(
        project_id,
        ProjectServerScopeUpdateRequest(
            expected_revision=1,
            sources=(ProjectServerScopeSource(
                kind=ScopeSourceKind.HOST,
                source_id=retained.machine_id,
                source_revision=retained.revision,
            ),),
        ),
    )

    scope = await service.session_scope(record.session_id)
    persisted = await store.get_session(record.session_id)
    assert scope.machine_ids == (retained.machine_id,)
    assert persisted is not None and persisted.scope_revision == scope.revision == 2
    assert disconnected == [removed.machine_id]
    assert not await service.is_session_target_allowed(record.session_id, (removed.machine_id,))
    assert await service.is_session_target_allowed(record.session_id, (retained.machine_id,))
