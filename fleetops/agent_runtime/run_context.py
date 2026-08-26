"""Immutable run specification and isolated per-request controls."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from uuid import uuid4

from fleetops.agent_runtime.budgets import BudgetTracker
from fleetops.agent_runtime.events import EventEmitter, EventSink
from fleetops.domain.project import ProjectAccessContext
from fleetops.domain.tool_contract import ToolContractSnapshot
from fleetops.domain.remote_scope import RemoteScopeContext


@dataclass(frozen=True, slots=True)
class RunSpec:
    agent_id: str
    agent_version: str
    workflow_id: str
    workflow_version: str
    environment_id: str
    model_id: str
    tool_snapshot: tuple[ToolContractSnapshot, ...]
    prompt_version: str
    policy_version: str
    plugin_snapshot: tuple[dict[str, object], ...] = ()
    plugin_instructions: tuple[dict[str, object], ...] = ()
    project_snapshot: dict[str, object] | None = None
    server_scope_snapshot: dict[str, object] | None = None

    def __post_init__(self) -> None:
        scalar_values = (
            self.agent_id,
            self.agent_version,
            self.workflow_id,
            self.workflow_version,
            self.environment_id,
            self.model_id,
            self.prompt_version,
            self.policy_version,
        )
        if not all(scalar_values):
            raise ValueError("run specification fields must not be empty")
        names = self.tool_names
        if names != tuple(sorted(names)):
            raise ValueError("RunSpec Tool snapshot must be sorted by name")
        if len(set(names)) != len(names):
            raise ValueError("RunSpec Tool snapshot must have unique names")

    @property
    def tool_names(self) -> tuple[str, ...]:
        """Names are derived from the frozen Tool contract, never stored separately."""

        return tuple(item.name for item in self.tool_snapshot)


class CancellationToken:
    def __init__(self) -> None:
        self._event = asyncio.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self) -> None:
        if self.is_cancelled:
            raise asyncio.CancelledError

    async def wait(self) -> None:
        await self._event.wait()


@dataclass(slots=True)
class RunUsageAccumulator:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    usage_reported: bool = True
    llm_latency_ms: int = 0
    tool_latency_ms: int = 0

    def record_llm(
        self, *, input_tokens: int, output_tokens: int, cached_tokens: int,
        latency_ms: int, usage_reported: bool,
    ) -> None:
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.cached_tokens += cached_tokens
        self.usage_reported = self.usage_reported and usage_reported
        self.llm_latency_ms += latency_ms

    def record_tool(self, *, latency_ms: int) -> None:
        self.tool_latency_ms += latency_ms


@dataclass(slots=True)
class RunContext:
    run_id: str
    actor_id: str
    spec: RunSpec
    budget: BudgetTracker
    cancellation: CancellationToken
    events: EventEmitter
    usage: RunUsageAccumulator
    session_id: str | None = None
    session_revision: int | None = None
    workspace_root: str | None = None
    resource_snapshot: tuple[dict[str, object], ...] = ()
    project_access: ProjectAccessContext | None = None
    remote_scope: RemoteScopeContext | None = None
    context_contribution_iteration: int = 0
    disabled_plugin_ids: frozenset[str] = frozenset()

    @classmethod
    def create(
        cls,
        *,
        actor_id: str,
        spec: RunSpec,
        budget: BudgetTracker,
        events: EventEmitter | None = None,
        event_sink: EventSink | None = None,
        cancellation: CancellationToken | None = None,
        run_id: str | None = None,
        session_id: str | None = None,
        session_revision: int | None = None,
        workspace_root: str | None = None,
        project_access: ProjectAccessContext | None = None,
        remote_scope: RemoteScopeContext | None = None,
        disabled_plugin_ids: frozenset[str] = frozenset(),
    ) -> RunContext:
        actual_run_id = run_id or uuid4().hex
        if not actor_id:
            raise ValueError("actor_id must not be empty")
        if events is None:
            if event_sink is None:
                raise ValueError("event_sink is required when events is not supplied")
            events = EventEmitter(actual_run_id, event_sink)
        if events.run_id != actual_run_id:
            raise ValueError("event emitter run_id does not match RunContext")
        if (session_id is None) != (session_revision is None):
            raise ValueError("session ID and revision must be supplied together")
        if session_revision is not None and session_revision < 1:
            raise ValueError("session revision must be positive")
        if project_access is not None:
            if project_access.actor_id != actor_id:
                raise ValueError("project access actor does not match RunContext")
            if session_id is None or project_access.session_id != session_id:
                raise ValueError("project access session does not match RunContext")
            if project_access.environment_id != spec.environment_id:
                raise ValueError("project access environment does not match RunContext")
            if workspace_root is not None and workspace_root != project_access.workspace_root:
                raise ValueError("workspace root does not match project access")
            workspace_root = project_access.workspace_root
        if remote_scope is not None:
            if session_id is None:
                raise ValueError("remote scope requires a persistent session")
            snapshot = spec.server_scope_snapshot
            if not isinstance(snapshot, dict) or any((
                snapshot.get("revision") != remote_scope.revision,
                snapshot.get("source_project_scope_revision")
                != remote_scope.source_project_scope_revision,
                snapshot.get("machine_ids") != list(remote_scope.machine_ids),
            )):
                raise ValueError("remote scope does not match RunSpec")
        return cls(
            run_id=actual_run_id,
            actor_id=actor_id,
            spec=spec,
            budget=budget,
            cancellation=cancellation or CancellationToken(),
            events=events,
            usage=RunUsageAccumulator(),
            session_id=session_id,
            session_revision=session_revision,
            workspace_root=workspace_root,
            project_access=project_access,
            remote_scope=remote_scope,
            disabled_plugin_ids=frozenset(disabled_plugin_ids),
        )
