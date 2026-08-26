"""Session mode and frozen scope authorization coordinator."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from fleetops.agents.fleetops.session_store import (
    SessionMode,
    SessionStatus,
    SessionStore,
)
from fleetops.tools.core.types import (
    SessionAuthorizationDecision,
    ToolDefinition,
)


class FleetOpsSessionToolAuthorizer:
    def __init__(
        self, store: SessionStore, *, managed_hosts: "SessionScopeAuthorizer | None" = None
    ) -> None:
        self._store = store
        self._managed_hosts = managed_hosts

    async def authorize(
        self,
        definition: ToolDefinition,
        arguments: Mapping[str, Any],
        target_ids: tuple[str, ...],
        *,
        session_id: str | None,
        workspace_root: str | None,
        actor_id: str,
        policy_version: str,
        identity_refs: tuple[str, ...] = (),
        effect_class: str | None = None,
        tool_binding_hash: str | None = None,
    ) -> SessionAuthorizationDecision:
        session = await self._store.get_session(session_id) if session_id is not None else None
        if session is not None and session.status is SessionStatus.HISTORICAL:
            return SessionAuthorizationDecision.DENY
        if target_ids:
            if session_id is None or session is None:
                return SessionAuthorizationDecision.DENY
            if self._managed_hosts is not None:
                if not await self._managed_hosts.is_session_target_allowed(session_id, target_ids):
                    return SessionAuthorizationDecision.DENY
            elif not set(target_ids).issubset(session.machine_scope):
                return SessionAuthorizationDecision.DENY
        if definition.read_only:
            return SessionAuthorizationDecision.ALLOW
        if session_id is None or workspace_root is None:
            return SessionAuthorizationDecision.DENY
        if (
            session is None
            or session.actor_id != actor_id
            or Path(session.workspace_root) != Path(workspace_root)
        ):
            return SessionAuthorizationDecision.DENY
        if not _workspace_paths_are_relative(arguments):
            return SessionAuthorizationDecision.DENY
        # Remote effects always require one explicit approval. A Session's
        # full-auto mode and reusable local grants cannot authorize SSH writes.
        if target_ids:
            return SessionAuthorizationDecision.ASK
        if session.mode is SessionMode.FULL_AUTO:
            return SessionAuthorizationDecision.ALLOW
        if await self.matching_grant_id(
            definition, arguments, target_ids,
            session_id=session_id, workspace_root=workspace_root,
            actor_id=actor_id, policy_version=policy_version,
            identity_refs=identity_refs,
            effect_class=effect_class,
            tool_binding_hash=tool_binding_hash,
        ):
            return SessionAuthorizationDecision.ALLOW
        return SessionAuthorizationDecision.ASK

    async def matching_grant_id(
        self,
        definition: ToolDefinition,
        arguments: Mapping[str, Any],
        target_ids: tuple[str, ...],
        *,
        session_id: str | None,
        workspace_root: str | None,
        actor_id: str,
        policy_version: str,
        identity_refs: tuple[str, ...] = (),
        effect_class: str | None = None,
        tool_binding_hash: str | None = None,
    ) -> str | None:
        if session_id is None or workspace_root is None or definition.read_only:
            return None
        session = await self._store.get_session(session_id)
        if session is None:
            return None
        paths = tuple(sorted(_grant_paths(arguments)))
        now = datetime.now(timezone.utc)
        for grant in await self._store.list_reusable_grants(session_id):
            if (
                grant.revoked_at is None
                and grant.expires_at > now
                and grant.actor_id == actor_id == session.actor_id
                and grant.tool_name == definition.name
                and grant.tool_schema_hash == definition.schema_hash
                and grant.tool_binding_hash == tool_binding_hash
                and grant.operation_family == definition.operation_family
                and grant.workspace_root == str(Path(workspace_root))
                and grant.path_scope == paths
                and grant.machine_scope == tuple(sorted(target_ids))
                and grant.identity_refs == tuple(sorted(identity_refs))
                and grant.effect_class == (effect_class or definition.effect_kind.value)
                # Session policy/config snapshots are historical metadata.
                # A reusable grant is checked against the policy passed by the
                # currently running runtime and its true scope binding only.
                and grant.policy_version == policy_version
                and grant.session_scope_revision == session.scope_revision
            ):
                return grant.grant_id
        return None


class SessionScopeAuthorizer(Protocol):
    async def is_session_target_allowed(
        self, session_id: str, target_ids: tuple[str, ...]
    ) -> bool: ...


def _workspace_paths_are_relative(arguments: Mapping[str, Any]) -> bool:
    for value in _workspace_paths(arguments):
        path = Path(value)
        if path.is_absolute() or ".." in path.parts:
            return False
    return True


def _workspace_paths(arguments: Mapping[str, Any]) -> tuple[str, ...]:
    values: list[str] = []
    for key in ("path", "local_path"):
        value = arguments.get(key)
        if isinstance(value, str):
            values.append(value)
    files = arguments.get("files")
    if isinstance(files, (list, tuple)):
        for item in files:
            if isinstance(item, Mapping) and isinstance(item.get("path"), str):
                values.append(item["path"])
            elif isinstance(item, str):
                values.append(item)
    return tuple(dict.fromkeys(values))


def _grant_paths(arguments: Mapping[str, Any]) -> tuple[str, ...]:
    values = list(_workspace_paths(arguments))
    remote_path = arguments.get("remote_path")
    if isinstance(remote_path, str):
        values.append(remote_path)
    return tuple(dict.fromkeys(values))
