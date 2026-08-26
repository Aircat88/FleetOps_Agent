"""Managed-host, group, and server-scope services for Phase 10."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from secrets import token_urlsafe
from typing import Protocol

from fleetops.application.managed_host_contracts import (
    HostConnectionTestResult,
    HostGroupCreateRequest,
    HostGroupDeleteRequest,
    HostGroupSummary,
    HostGroupUpdateRequest,
    HostKeyFingerprint,
    HostKeyStatus,
    HostKeyTrustRequest,
    HostReachability,
    ManagedHostCreateRequest,
    ManagedHostUpdateRequest,
    ManagedHostStatus,
    ManagedHostSummary,
    Phase10ApiErrorCode,
    ProjectServerScopeUpdateRequest,
    ProjectServerScopeSyncPreview,
    RemoteScopeMachineSummary,
    ScopeSourceKind,
    ServerScopeSnapshot,
    SessionServerScopeUpdateRequest,
)
from fleetops.application.ports.credential_store import CredentialStore
from fleetops.application.ports.managed_hosts import ManagedHostStore
from fleetops.application.ports.remote_access import MachineConnectionSpec
from fleetops.application.ports.target_resolver import (
    TargetResolutionError,
    TargetResolutionRequest,
    TargetResolver,
)
from fleetops.domain.machine import CredentialRef
from fleetops.domain.managed_host import (
    ManagedHostGroupRecord,
    ManagedHostRecord,
    ProjectServerScopeRecord,
    SessionServerScopeRecord,
)


class ManagedHostServiceError(ValueError):
    def __init__(self, code: Phase10ApiErrorCode, message: str) -> None:
        self.code = code
        self.safe_message = message
        super().__init__(message)


class ProjectScopeChangeHandler(Protocol):
    """Reconcile active Sessions after their Project's upper bound shrinks."""

    async def reconcile_project_scope(
        self,
        *,
        project_id: str,
        allowed_machine_ids: tuple[str, ...],
        project_scope_revision: int,
    ) -> None: ...


class ManagedHostService:
    """The only production directory for direct Linux SSH host identities."""

    def __init__(self, store: ManagedHostStore, credentials: CredentialStore) -> None:
        self._store = store
        self._credentials = credentials
        self._project_scope_change_handler: ProjectScopeChangeHandler | None = None

    def set_project_scope_change_handler(
        self, handler: ProjectScopeChangeHandler
    ) -> None:
        self._project_scope_change_handler = handler

    async def create_host(self, request: ManagedHostCreateRequest) -> ManagedHostSummary:
        now = datetime.now(timezone.utc)
        machine_id = f"srv-{token_urlsafe(12)}"
        credential_ref = await self._credentials.put(
            f"managed-host:{machine_id}", request.credential.kind,
            request.credential.secret.get_secret_value(),
            passphrase=(
                request.credential.private_key_passphrase.get_secret_value()
                if request.credential.private_key_passphrase is not None else None
            ),
        )
        record = ManagedHostRecord(
            machine_id=machine_id, display_name=request.display_name.strip(),
            address=request.address, port=request.port, username=request.username,
            working_directory=request.working_directory, role=request.role,
            labels=tuple(sorted(request.labels)), credential_ref=credential_ref,
            connect_timeout_seconds=request.connect_timeout_seconds,
            command_timeout_seconds=request.command_timeout_seconds,
            status=ManagedHostStatus.ACTIVE, revision=1,
            host_key_status=HostKeyStatus.UNTRUSTED, host_key=None,
            reachability=HostReachability.UNKNOWN, last_checked_at=None,
            safe_error_code=None, created_at=now, updated_at=now,
        )
        try:
            await self._store.create_managed_host(record)
        except Exception:
            remover = getattr(self._credentials, "remove", None)
            if remover is not None:
                await remover(credential_ref)
            raise
        return _host_summary(record)

    async def list_hosts(self) -> tuple[ManagedHostSummary, ...]:
        return tuple(_host_summary(item) for item in await self._store.list_managed_hosts())

    async def host(self, machine_id: str) -> ManagedHostRecord:
        record = await self._store.get_managed_host(machine_id)
        if record is None:
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.HOST_NOT_FOUND, "Managed server was not found"
            )
        return record

    async def connection_spec(self, machine_id: str) -> MachineConnectionSpec:
        host = await self.host(machine_id)
        if host.status is not ManagedHostStatus.ACTIVE:
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.HOST_ARCHIVED, "Managed server is archived"
            )
        if host.host_key_status is HostKeyStatus.MISMATCH:
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.HOST_KEY_MISMATCH,
                "Managed server host key no longer matches the trusted identity",
            )
        if host.host_key_status is not HostKeyStatus.TRUSTED or host.host_key is None:
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.HOST_KEY_UNTRUSTED,
                "Managed server identity must be explicitly trusted before use",
            )
        return MachineConnectionSpec(
            machine_id=host.machine_id, address=host.address, port=host.port,
            username=host.username, credential_ref=host.credential_ref,
            config_revision=host.revision,
            connect_timeout_seconds=host.connect_timeout_seconds,
            command_timeout_seconds=host.command_timeout_seconds,
            working_directory=host.working_directory, host_key=host.host_key,
        )

    async def probe_spec(self, machine_id: str) -> MachineConnectionSpec:
        """Return connection metadata for the explicit pre-trust fingerprint probe."""

        host = await self.host(machine_id)
        if host.status is not ManagedHostStatus.ACTIVE:
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.HOST_ARCHIVED, "Managed server is archived"
            )
        return MachineConnectionSpec(
            machine_id=host.machine_id, address=host.address, port=host.port,
            username=host.username, credential_ref=host.credential_ref,
            config_revision=host.revision,
            connect_timeout_seconds=host.connect_timeout_seconds,
            command_timeout_seconds=host.command_timeout_seconds,
            working_directory=host.working_directory, host_key=None,
        )

    async def record_connection_test(
        self, machine_id: str, *, reachability: HostReachability,
        observed_key: HostKeyFingerprint | None, latency_ms: int | None,
        safe_error_code: Phase10ApiErrorCode | None = None,
    ) -> HostConnectionTestResult:
        host = await self.host(machine_id)
        now = datetime.now(timezone.utc)
        key_status = host.host_key_status
        if observed_key is not None and host.host_key is not None and observed_key != host.host_key:
            key_status = HostKeyStatus.MISMATCH
        elif host.host_key_status is HostKeyStatus.MISMATCH and observed_key == host.host_key:
            key_status = HostKeyStatus.TRUSTED
        updated = replace(
            host, revision=host.revision + 1, host_key_status=key_status,
            host_key=host.host_key or observed_key, reachability=reachability,
            last_checked_at=now, safe_error_code=safe_error_code.value if safe_error_code else None,
            updated_at=now,
        )
        if not await self._store.compare_and_set_managed_host(
            updated, expected_revision=host.revision
        ):
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.STALE_REVISION, "Managed server changed during connection test"
            )
        await self._store.append_host_health_event(
            machine_id, reachability=reachability.value,
            safe_error_code=safe_error_code.value if safe_error_code else None,
            observed_key=observed_key, checked_at=now,
        )
        return HostConnectionTestResult(
            machine_id=machine_id, reachability=reachability, checked_at=now,
            latency_ms=latency_ms, host_key_status=key_status,
            observed_host_key=observed_key, safe_error_code=safe_error_code,
        )

    async def trust_host_key(
        self, machine_id: str, request: HostKeyTrustRequest
    ) -> ManagedHostSummary:
        host = await self.host(machine_id)
        if host.revision != request.expected_revision:
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.STALE_REVISION, "Managed server revision is stale"
            )
        if host.host_key is None or host.host_key != request.fingerprint:
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.HOST_KEY_UNTRUSTED,
                "Trust the exact fingerprint returned by the latest connection test",
            )
        now = datetime.now(timezone.utc)
        updated = replace(
            host, revision=host.revision + 1, host_key_status=HostKeyStatus.TRUSTED,
            safe_error_code=None, updated_at=now,
        )
        if not await self._store.compare_and_set_managed_host(
            updated, expected_revision=host.revision
        ):
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.STALE_REVISION, "Managed server revision is stale"
            )
        return _host_summary(updated)

    async def set_archived(
        self, machine_id: str, *, expected_revision: int, archived: bool
    ) -> ManagedHostSummary:
        host = await self.host(machine_id)
        if host.revision != expected_revision:
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.STALE_REVISION, "Managed server revision is stale"
            )
        now = datetime.now(timezone.utc)
        updated = replace(
            host, revision=host.revision + 1,
            status=ManagedHostStatus.ARCHIVED if archived else ManagedHostStatus.ACTIVE,
            updated_at=now,
        )
        if not await self._store.compare_and_set_managed_host(
            updated, expected_revision=host.revision
        ):
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.STALE_REVISION, "Managed server revision is stale"
            )
        return _host_summary(updated)

    async def update_host(
        self, machine_id: str, request: ManagedHostUpdateRequest
    ) -> ManagedHostSummary:
        """Replace safe metadata and rotate credentials without exposing either secret."""

        host = await self.host(machine_id)
        if host.revision != request.expected_revision:
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.STALE_REVISION, "Managed server revision is stale"
            )
        credential_ref = host.credential_ref
        rotated_credential = False
        if request.credential is not None:
            # Use a new immutable reference so a racing stale update cannot invalidate
            # the credential currently referenced by the stored host record.
            credential_ref = await self._credentials.put(
                f"managed-host:{machine_id}:credential:{host.revision + 1}",
                request.credential.kind,
                request.credential.secret.get_secret_value(),
                passphrase=(
                    request.credential.private_key_passphrase.get_secret_value()
                    if request.credential.private_key_passphrase is not None else None
                ),
            )
            rotated_credential = True
        endpoint_changed = (host.address, host.port) != (request.address, request.port)
        connection_changed = endpoint_changed or host.username != request.username or rotated_credential
        now = datetime.now(timezone.utc)
        updated = replace(
            host,
            display_name=request.display_name.strip(), address=request.address,
            port=request.port, username=request.username,
            working_directory=request.working_directory, role=request.role,
            labels=tuple(sorted(request.labels)), credential_ref=credential_ref,
            connect_timeout_seconds=request.connect_timeout_seconds,
            command_timeout_seconds=request.command_timeout_seconds,
            revision=host.revision + 1,
            host_key_status=(HostKeyStatus.UNTRUSTED if endpoint_changed else host.host_key_status),
            host_key=(None if endpoint_changed else host.host_key),
            reachability=(HostReachability.UNKNOWN if connection_changed else host.reachability),
            last_checked_at=(None if connection_changed else host.last_checked_at),
            safe_error_code=None, updated_at=now,
        )
        if not await self._store.compare_and_set_managed_host(
            updated, expected_revision=host.revision
        ):
            if rotated_credential:
                remover = getattr(self._credentials, "remove", None)
                if remover is not None:
                    await remover(credential_ref)
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.STALE_REVISION, "Managed server revision is stale"
            )
        if rotated_credential:
            remover = getattr(self._credentials, "remove", None)
            if remover is not None:
                await remover(host.credential_ref)
        return _host_summary(updated)

    async def create_group(self, request: HostGroupCreateRequest) -> HostGroupSummary:
        await self._require_active_hosts(request.machine_ids)
        now = datetime.now(timezone.utc)
        record = ManagedHostGroupRecord(
            group_id=f"grp-{token_urlsafe(12)}", display_name=request.display_name.strip(),
            machine_ids=tuple(request.machine_ids), revision=1, updated_at=now,
        )
        await self._store.create_host_group(record)
        return await self._group_summary(record)

    async def update_group(
        self, group_id: str, request: HostGroupUpdateRequest
    ) -> HostGroupSummary:
        group = await self._group(group_id)
        if group.revision != request.expected_revision:
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.STALE_REVISION, "Server group revision is stale"
            )
        await self._require_active_hosts(request.machine_ids)
        updated = replace(
            group, display_name=request.display_name.strip(), machine_ids=tuple(request.machine_ids),
            revision=group.revision + 1, updated_at=datetime.now(timezone.utc),
        )
        if not await self._store.compare_and_set_host_group(updated, expected_revision=group.revision):
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.STALE_REVISION, "Server group revision is stale"
            )
        return await self._group_summary(updated)

    async def delete_group(
        self, group_id: str, request: HostGroupDeleteRequest
    ) -> int:
        """Delete a logical group while preserving or deliberately removing references."""

        group = await self._group(group_id)
        if group.revision != request.expected_revision:
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.STALE_REVISION, "Server group revision is stale"
            )
        project_scopes = tuple(
            scope for scope in await self._project_scopes()
            if any(
                kind == ScopeSourceKind.GROUP.value and source_id == group_id
                for kind, source_id, _ in scope.sources
            )
        )
        host_sources_list: list[tuple[str, str, int]] = []
        for machine_id in group.machine_ids:
            host = await self.host(machine_id)
            host_sources_list.append((
                ScopeSourceKind.HOST.value,
                host.machine_id,
                host.revision,
            ))
        host_sources = tuple(host_sources_list)
        for scope in project_scopes:
            replacement: list[tuple[str, str, int]] = []
            identities: set[tuple[str, str]] = set()
            for source in scope.sources:
                replacements = (
                    host_sources
                    if (
                        request.preserve_project_snapshots
                        and source[0] == ScopeSourceKind.GROUP.value
                        and source[1] == group_id
                    )
                    else ()
                    if source[0] == ScopeSourceKind.GROUP.value and source[1] == group_id
                    else (source,)
                )
                for item in replacements:
                    identity = (item[0], item[1])
                    if identity not in identities:
                        identities.add(identity)
                        replacement.append(item)
            sources = tuple(replacement)
            machine_ids = await self._expand_scope_sources(sources)
            updated = replace(
                scope,
                revision=scope.revision + 1,
                machine_ids=machine_ids,
                sources=sources,
                updated_at=datetime.now(timezone.utc),
            )
            if not await self._store.compare_and_set_project_server_scope(
                updated, expected_revision=scope.revision
            ):
                raise ManagedHostServiceError(
                    Phase10ApiErrorCode.STALE_REVISION,
                    "Project server scope changed while deleting the server group",
                )
            removed_machine_ids = tuple(
                machine_id for machine_id in scope.machine_ids
                if machine_id not in machine_ids
            )
            if removed_machine_ids and self._project_scope_change_handler is not None:
                await self._project_scope_change_handler.reconcile_project_scope(
                    project_id=scope.project_id,
                    allowed_machine_ids=machine_ids,
                    project_scope_revision=updated.revision,
                )
        if not await self._store.delete_host_group(
            group_id, expected_revision=group.revision
        ):
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.STALE_REVISION, "Server group revision is stale"
            )
        return len(project_scopes)

    async def list_groups(self) -> tuple[HostGroupSummary, ...]:
        return tuple(
            [await self._group_summary(item) for item in await self._store.list_host_groups()]
        )

    async def group_members(self, group_id: str) -> tuple[str, ...]:
        return (await self._group(group_id)).machine_ids

    async def group_summary(self, group_id: str) -> HostGroupSummary:
        return await self._group_summary(await self._group(group_id))

    async def update_project_scope(
        self, project_id: str, request: ProjectServerScopeUpdateRequest
    ) -> ServerScopeSnapshot:
        sources = tuple((item.kind.value, item.source_id, item.source_revision) for item in request.sources)
        machine_ids = await self._expand_scope_sources(sources)
        existing = await self._store.list_project_server_scope(project_id)
        if existing is None:
            if request.expected_revision != 1:
                raise ManagedHostServiceError(
                    Phase10ApiErrorCode.STALE_REVISION, "Project server scope revision is stale"
                )
            record = ProjectServerScopeRecord(
                project_id=project_id, revision=1, machine_ids=machine_ids,
                sources=sources, updated_at=datetime.now(timezone.utc),
            )
            await self._store.create_project_server_scope(record)
        else:
            if existing.revision != request.expected_revision:
                raise ManagedHostServiceError(
                    Phase10ApiErrorCode.STALE_REVISION, "Project server scope revision is stale"
                )
            record = replace(
                existing, revision=existing.revision + 1, machine_ids=machine_ids,
                sources=sources, updated_at=datetime.now(timezone.utc),
            )
            if not await self._store.compare_and_set_project_server_scope(
                record, expected_revision=existing.revision
            ):
                raise ManagedHostServiceError(
                    Phase10ApiErrorCode.STALE_REVISION, "Project server scope revision is stale"
                )
        removed_machine_ids = tuple(
            machine_id
            for machine_id in (existing.machine_ids if existing is not None else ())
            if machine_id not in machine_ids
        )
        if removed_machine_ids and self._project_scope_change_handler is not None:
            await self._project_scope_change_handler.reconcile_project_scope(
                project_id=project_id,
                allowed_machine_ids=machine_ids,
                project_scope_revision=record.revision,
            )
        return await self.project_scope(project_id)

    async def project_scope(self, project_id: str) -> ServerScopeSnapshot:
        scope = await self._store.list_project_server_scope(project_id)
        if scope is None:
            return ServerScopeSnapshot(revision=1, machine_ids=(), machines=())
        return ServerScopeSnapshot(
            revision=scope.revision, machine_ids=scope.machine_ids,
            machines=await self._scope_machines(scope.machine_ids),
        )

    async def project_scope_sources(
        self, project_id: str
    ) -> tuple[tuple[str, str, int], ...]:
        scope = await self._store.list_project_server_scope(project_id)
        return scope.sources if scope is not None else ()

    async def project_scope_sync_preview(
        self, project_id: str, *, expected_revision: int
    ) -> ProjectServerScopeSyncPreview:
        scope = await self._store.list_project_server_scope(project_id)
        if scope is None or scope.revision != expected_revision:
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.STALE_REVISION, "Project server scope revision is stale"
            )
        sources: list[tuple[str, str, int]] = []
        for kind, source_id, _source_revision in scope.sources:
            if kind == ScopeSourceKind.GROUP.value:
                source = await self._group(source_id)
            elif kind == ScopeSourceKind.HOST.value:
                source = await self.host(source_id)
            else:
                raise ManagedHostServiceError(
                    Phase10ApiErrorCode.PROJECT_SCOPE_DENIED,
                    "Unknown project server source",
                )
            sources.append((kind, source_id, source.revision))
        refreshed = tuple(sources)
        machine_ids = await self._expand_scope_sources(refreshed)
        return ProjectServerScopeSyncPreview(
            revision=scope.revision,
            sources=tuple(
                {"kind": kind, "source_id": source_id, "source_revision": revision}
                for kind, source_id, revision in refreshed
            ),
            added_machine_ids=tuple(
                machine_id for machine_id in machine_ids if machine_id not in scope.machine_ids
            ),
            removed_machine_ids=tuple(
                machine_id for machine_id in scope.machine_ids if machine_id not in machine_ids
            ),
        )

    async def freeze_session_scope(self, session_id: str, project_id: str) -> ServerScopeSnapshot:
        project_scope = await self._store.list_project_server_scope(project_id)
        project_revision = project_scope.revision if project_scope is not None else 1
        candidates = project_scope.machine_ids if project_scope is not None else ()
        machine_ids = await self._effective_machine_ids(candidates)
        record = SessionServerScopeRecord(
            session_id=session_id, revision=1,
            source_project_scope_revision=project_revision, machine_ids=machine_ids,
            updated_at=datetime.now(timezone.utc),
        )
        await self._store.create_session_server_scope(record)
        return ServerScopeSnapshot(
            revision=record.revision, source_project_scope_revision=project_revision,
            machine_ids=record.machine_ids, machines=await self._scope_machines(record.machine_ids),
        )

    async def session_scope(self, session_id: str) -> ServerScopeSnapshot:
        scope = await self._store.get_session_server_scope(session_id)
        if scope is None:
            return ServerScopeSnapshot(revision=1, machine_ids=(), machines=())
        return ServerScopeSnapshot(
            revision=scope.revision,
            source_project_scope_revision=scope.source_project_scope_revision,
            machine_ids=scope.machine_ids, machines=await self._scope_machines(scope.machine_ids),
        )

    async def update_session_scope(
        self, session_id: str, project_id: str, request: SessionServerScopeUpdateRequest
    ) -> ServerScopeSnapshot:
        scope = await self._store.get_session_server_scope(session_id)
        if scope is None or scope.revision != request.expected_revision:
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.STALE_REVISION, "Session server scope revision is stale"
            )
        project_scope = await self._store.list_project_server_scope(project_id)
        allowed = set(project_scope.machine_ids if project_scope is not None else ())
        desired = tuple(request.enabled_machine_ids)
        if not set(desired).issubset(allowed):
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.SESSION_SCOPE_DENIED,
                "Session can only keep servers allowed by its project",
            )
        effective = await self._effective_machine_ids(desired)
        if set(effective) != set(desired):
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.SESSION_SCOPE_DENIED,
                "Session can only enable active, trusted servers",
            )
        updated = replace(
            scope, revision=scope.revision + 1, machine_ids=desired,
            updated_at=datetime.now(timezone.utc),
        )
        if not await self._store.compare_and_set_session_server_scope(
            updated, expected_revision=scope.revision
        ):
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.STALE_REVISION, "Session server scope revision is stale"
            )
        return await self.session_scope(session_id)

    async def restrict_session_scope(
        self,
        session_id: str,
        *,
        allowed_machine_ids: tuple[str, ...],
        source_project_scope_revision: int,
    ) -> ServerScopeSnapshot:
        """Remove targets made invalid by a Project range contraction."""

        scope = await self._store.get_session_server_scope(session_id)
        if scope is None:
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.SESSION_SCOPE_DENIED,
                "Session server scope was not found",
            )
        allowed = set(allowed_machine_ids)
        machine_ids = tuple(
            machine_id for machine_id in scope.machine_ids if machine_id in allowed
        )
        if machine_ids == scope.machine_ids:
            return await self.session_scope(session_id)
        updated = replace(
            scope,
            revision=scope.revision + 1,
            source_project_scope_revision=source_project_scope_revision,
            machine_ids=machine_ids,
            updated_at=datetime.now(timezone.utc),
        )
        if not await self._store.compare_and_set_session_server_scope(
            updated, expected_revision=scope.revision
        ):
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.STALE_REVISION,
                "Session server scope changed during Project range reconciliation",
            )
        return await self.session_scope(session_id)

    async def is_session_target_allowed(self, session_id: str, target_ids: tuple[str, ...]) -> bool:
        scope = await self._store.get_session_server_scope(session_id)
        if scope is None or not set(target_ids).issubset(scope.machine_ids):
            return False
        session = await self._store.get_session(session_id)
        if session is None:
            return False
        project_scope = await self._store.list_project_server_scope(session.project_id)
        if project_scope is None or not set(target_ids).issubset(project_scope.machine_ids):
            return False
        return set(await self._effective_machine_ids(target_ids)) == set(target_ids)

    async def resolve_targets(self, target_ids: tuple[str, ...]) -> tuple[str, ...]:
        if not target_ids:
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.PROJECT_SCOPE_DENIED, "A managed server target is required"
            )
        resolved = tuple(dict.fromkeys(target_ids))
        if len(await self._effective_machine_ids(resolved)) != len(resolved):
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.HOST_KEY_UNTRUSTED,
                "Target server is not active with a trusted identity",
            )
        return resolved

    async def _group(self, group_id: str) -> ManagedHostGroupRecord:
        group = await self._store.get_host_group(group_id)
        if group is None:
            raise ManagedHostServiceError(
                Phase10ApiErrorCode.HOST_NOT_FOUND, "Server group was not found"
            )
        return group

    async def _group_summary(self, group: ManagedHostGroupRecord) -> HostGroupSummary:
        references = 0
        for scope in await self._project_scopes():
            references += sum(
                kind == ScopeSourceKind.GROUP.value and source_id == group.group_id
                for kind, source_id, _ in scope.sources
            )
        return HostGroupSummary(
            group_id=group.group_id, display_name=group.display_name,
            member_count=len(group.machine_ids), project_reference_count=references,
            revision=group.revision, updated_at=group.updated_at,
        )

    async def _project_scopes(self) -> tuple[ProjectServerScopeRecord, ...]:
        return await self._store.list_all_project_server_scopes()

    async def _expand_scope_sources(
        self, sources: tuple[tuple[str, str, int], ...]
    ) -> tuple[str, ...]:
        machine_ids: list[str] = []
        for kind, source_id, source_revision in sources:
            if kind == ScopeSourceKind.HOST.value:
                host = await self.host(source_id)
                if host.revision != source_revision or host.status is not ManagedHostStatus.ACTIVE:
                    raise ManagedHostServiceError(
                        Phase10ApiErrorCode.PROJECT_SCOPE_DENIED,
                        "Project source server changed or is archived",
                    )
                machine_ids.append(host.machine_id)
            elif kind == ScopeSourceKind.GROUP.value:
                group = await self._group(source_id)
                if group.revision != source_revision:
                    raise ManagedHostServiceError(
                        Phase10ApiErrorCode.PROJECT_SCOPE_DENIED,
                        "Project source server group changed",
                    )
                await self._require_active_hosts(group.machine_ids)
                machine_ids.extend(group.machine_ids)
            else:
                raise ManagedHostServiceError(
                    Phase10ApiErrorCode.PROJECT_SCOPE_DENIED, "Unknown project server source"
                )
        return tuple(dict.fromkeys(machine_ids))

    async def _require_active_hosts(self, machine_ids: tuple[str, ...]) -> None:
        for machine_id in machine_ids:
            host = await self.host(machine_id)
            if host.status is not ManagedHostStatus.ACTIVE:
                raise ManagedHostServiceError(
                    Phase10ApiErrorCode.HOST_ARCHIVED, "Server group cannot include an archived server"
                )

    async def _effective_machine_ids(self, machine_ids: tuple[str, ...]) -> tuple[str, ...]:
        result: list[str] = []
        for machine_id in machine_ids:
            host = await self.host(machine_id)
            if host.status is ManagedHostStatus.ACTIVE and host.host_key_status is HostKeyStatus.TRUSTED:
                result.append(machine_id)
        return tuple(result)

    async def _scope_machines(
        self, machine_ids: tuple[str, ...]
    ) -> tuple[RemoteScopeMachineSummary, ...]:
        groups = await self._store.list_host_groups()
        group_names: dict[str, list[str]] = {}
        for group in groups:
            for machine_id in group.machine_ids:
                group_names.setdefault(machine_id, []).append(group.display_name)
        records = []
        for machine_id in machine_ids:
            host = await self.host(machine_id)
            records.append(RemoteScopeMachineSummary(
                machine_id=host.machine_id, display_name=host.display_name, role=host.role,
                labels=host.labels, group_names=tuple(sorted(group_names.get(machine_id, []))),
                host_key_status=host.host_key_status, reachability=host.reachability,
            ))
        return tuple(records)


def _host_summary(host: ManagedHostRecord) -> ManagedHostSummary:
    return ManagedHostSummary(
        machine_id=host.machine_id, display_name=host.display_name, address=host.address,
        port=host.port, username=host.username, working_directory=host.working_directory,
        role=host.role, labels=host.labels,
        connect_timeout_seconds=host.connect_timeout_seconds,
        command_timeout_seconds=host.command_timeout_seconds,
        status=host.status, revision=host.revision, credential_configured=True,
        host_key_status=host.host_key_status, reachability=host.reachability,
        last_checked_at=host.last_checked_at,
        safe_error_code=(
            Phase10ApiErrorCode(host.safe_error_code) if host.safe_error_code else None
        ),
    )


class ManagedHostTargetResolver(TargetResolver):
    """Accept only stable IDs registered in the managed-host authority."""

    def __init__(self, hosts: ManagedHostService) -> None:
        self._hosts = hosts

    async def resolve(self, request: TargetResolutionRequest) -> tuple[str, ...]:
        payload = request.validated_input.model_dump()
        raw = payload.get("target_ids")
        if not isinstance(raw, (tuple, list)) or not raw:
            location = payload.get("location")
            if isinstance(location, dict) and location.get("kind") == "remote":
                machine_id = location.get("machine_id")
                raw = (machine_id,) if isinstance(machine_id, str) and machine_id else ()
        if not isinstance(raw, (tuple, list)) or not raw:
            return ()
        try:
            return await self._hosts.resolve_targets(tuple(str(item) for item in raw))
        except ManagedHostServiceError as exc:
            raise TargetResolutionError(exc.safe_message) from exc
