"""Session mode, scope, and TaskPlan authorization coordinator."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fleetops.agents.fleetops.plan import compare_plan_materials
from fleetops.agents.fleetops.session_store import SessionMode, SessionPhase, SessionStore
from fleetops.tools.core.types import (
    SessionAuthorizationDecision, ToolDefinition, ToolRisk,
)


class FleetOpsSessionToolAuthorizer:
    def __init__(self, store: SessionStore) -> None:
        self._store = store

    async def authorize(
        self,
        definition: ToolDefinition,
        arguments: Mapping[str, Any],
        target_ids: tuple[str, ...],
        *,
        session_id: str | None,
        workspace_root: str | None,
    ) -> SessionAuthorizationDecision:
        if definition.read_only:
            return SessionAuthorizationDecision.ALLOW
        if session_id is None:
            return SessionAuthorizationDecision.DENY
        session = await self._store.get_session(session_id)
        if session is None or session.workspace_root != workspace_root:
            return SessionAuthorizationDecision.DENY
        if not set(target_ids).issubset(session.machine_scope):
            return SessionAuthorizationDecision.REPLAN
        get_plan = getattr(self._store, "get_task_plan", None)
        plan = await get_plan(session_id) if get_plan is not None else None
        if plan is None or plan.status.value != "approved":
            return SessionAuthorizationDecision.REPLAN
        paths = _paths(arguments)
        deviation = compare_plan_materials(
            plan,
            workspace_root=session.workspace_root,
            machine_ids=target_ids,
            files=paths,
            operation_family=definition.operation_family,
            operation_aliases=(definition.name,),
        )
        if deviation.material:
            return SessionAuthorizationDecision.REPLAN
        matching = tuple(
            step for step in plan.steps
            if step.operation_family in {
                definition.operation_family,
                definition.name,
            }
            and set(paths).issubset(step.files)
            and set(target_ids).issubset(step.machine_ids or plan.machine_scope)
        )
        if session.phase is SessionPhase.AWAITING_EFFECT_APPROVAL:
            if any(step.requires_effect_approval for step in matching):
                return SessionAuthorizationDecision.ASK
            if definition.risk is ToolRisk.HIGH:
                return SessionAuthorizationDecision.ASK
            return SessionAuthorizationDecision.DENY
        if session.phase not in {SessionPhase.EXECUTING, SessionPhase.VERIFYING}:
            return SessionAuthorizationDecision.DENY
        if session.mode is SessionMode.FULL_AUTO:
            return SessionAuthorizationDecision.ALLOW
        if any(step.requires_effect_approval for step in matching):
            return SessionAuthorizationDecision.ASK
        if definition.risk is ToolRisk.HIGH:
            return SessionAuthorizationDecision.ASK
        return SessionAuthorizationDecision.ALLOW


def _paths(arguments: Mapping[str, Any]) -> tuple[str, ...]:
    values = []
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
