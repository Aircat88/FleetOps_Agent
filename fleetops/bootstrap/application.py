"""Explicit assembly for the governed FleetOps product application."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from fleetops.agent_runtime.events import CompositeEventSink, EventSink
from fleetops.agent_runtime.run_context import RunContext, RunSpec
from fleetops.agents.fleetops.agent import FleetOpsAgent
from fleetops.agents.fleetops.context import FleetOpsContextAssembler
from fleetops.agents.fleetops.prompts import PROMPT_VERSION
from fleetops.agents.fleetops.session_service import (
    FleetOpsSessionService,
    SessionRunObserver,
)
from fleetops.agents.fleetops.workflow import WORKFLOW_ID, WORKFLOW_VERSION
from fleetops.application.services.inventory_service import (
    InventoryService,
    InventoryTargetResolver,
)
from fleetops.application.services.controlled_execution_service import ControlledExecutionService
from fleetops.application.services.deny_patterns import DenyPatternMatcher
from fleetops.application.services.permission_service import FleetOpsPolicy
from fleetops.application.services.run_audit import RunAuditService
from fleetops.bootstrap.runtime import RuntimeBundle, build_runtime, new_run_context
from fleetops.config.agent_tools import load_agent_tool_config
from fleetops.config.application import FleetOpsSettings
from fleetops.config.policy import load_deny_patterns, load_policy_config
from fleetops.config.context import ContextSettings
from fleetops.config.runtime import RuntimeSettings
from fleetops.infrastructure.audit.jsonl import JsonlAuditPort
from fleetops.infrastructure.inventory.yaml_repository import YamlInventoryRepository
from fleetops.infrastructure.observability.event_sinks import (
    BestEffortEventSink,
    DiscardEventSink,
    JsonlEventSink,
)
from fleetops.infrastructure.persistence.file_evidence import FileEvidencePort
from fleetops.infrastructure.remote.asyncssh_adapter import AsyncSSHRemoteAccess
from fleetops.infrastructure.local.process_executor import LocalProcessExecutor
from fleetops.infrastructure.session.in_memory import InMemorySessionRepository
from fleetops.interfaces.events import ProductEventSink, RuntimeProductEventProjector
from fleetops.llm.client import LLMClient
from fleetops.security.redaction import SecretRedactor
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.loader import ToolLoader


@dataclass(frozen=True, slots=True)
class FleetOpsApplication:
    runtime: RuntimeBundle
    agent: FleetOpsAgent
    sessions: FleetOpsSessionService
    inventory: InventoryService
    remote: AsyncSSHRemoteAccess
    evidence: FileEvidencePort
    audit: JsonlAuditPort
    event_sink: EventSink
    local_executor: LocalProcessExecutor
    default_workspace_root: Path

    async def close(self) -> None:
        await self.remote.close()
        await self.local_executor.cleanup_orphans()


def build_fleetops_application(
    llm: LLMClient,
    *,
    runtime_settings: RuntimeSettings | None = None,
    context_settings: ContextSettings | None = None,
    application_settings: FleetOpsSettings | None = None,
    redaction_secrets: tuple[str, ...] = (),
    product_event_sink: ProductEventSink | None = None,
    runtime_event_sink: EventSink | None = None,
    session_run_observer: SessionRunObserver | None = None,
) -> FleetOpsApplication:
    runtime_config = runtime_settings or RuntimeSettings()
    context_config = context_settings or ContextSettings()
    app_config = application_settings or FleetOpsSettings()
    default_workspace_root = app_config.workspace_root.resolve()
    default_workspace_root.mkdir(parents=True, exist_ok=True)
    inventory = InventoryService(
        YamlInventoryRepository(app_config.inventory_path).load()
    )
    evidence = FileEvidencePort(app_config.evidence_root)
    audit = JsonlAuditPort(app_config.audit_path)
    remote = AsyncSSHRemoteAccess(
        inventory,
        max_concurrent_hosts=runtime_config.max_concurrent_hosts,
    )
    policy_config = load_policy_config(app_config.policy_path)
    if (
        policy_config.environment_id != inventory.environment_id
        or policy_config.environment_kind != inventory.environment_kind
    ):
        raise ValueError("Policy environment does not match Inventory")
    deny_patterns = load_deny_patterns(app_config.deny_patterns_path)
    remote_deny = DenyPatternMatcher.from_config(deny_patterns, target="remote")
    local_deny = DenyPatternMatcher.from_config(deny_patterns, target="local")
    local_executor = LocalProcessExecutor(
        default_observe_window_ms=8000,
        global_timeout_ms=300_000,
    )
    policy = FleetOpsPolicy(
        inventory.environment_id,
        environment_kind=inventory.environment_kind,
        version=policy_config.version,
        allowed_actor_ids=policy_config.allowed_actor_ids,
        rules=policy_config.command_rules(),
        deny_matcher=remote_deny,
        local_deny_matcher=local_deny,
    )
    controlled_execution = ControlledExecutionService(
        remote, audit, inventory.inventory.ssh.working_directory
    )
    agent_config = load_agent_tool_config(app_config.agent_config_path)
    tool_deps = ToolDependencies(
        inventory=inventory,
        remote_access=remote,
        controlled_execution=controlled_execution,
        local_executor=local_executor,
        local_deny_matcher=local_deny,
    )
    registry = ToolLoader().load(agent_config.tools, tool_deps)
    if any(not item.read_only for item in registry.snapshot().definitions):
        if not policy_config.has_write_approval_rule:
            raise ValueError("Write Tool requires an approval-required policy rule")
    runtime = build_runtime(
        llm,
        runtime_config,
        registry,
        policy,
        InventoryTargetResolver(inventory),
        audit,
        evidence,
        SecretRedactor(redaction_secrets),
        environment_id=inventory.environment_id,
        inventory=inventory,
    )
    agent = FleetOpsAgent.create(
        runtime=runtime.runtime,
        tool_names=agent_config.tools,
        tool_registry=registry,
        assembler=FleetOpsContextAssembler(context_config),
        run_audit=RunAuditService(audit),
    )
    event_sink: EventSink = (
        BestEffortEventSink(JsonlEventSink(app_config.trace_path))
        if app_config.trace_enabled
        else DiscardEventSink()
    )
    if runtime_event_sink is not None:
        event_sink = CompositeEventSink((event_sink, runtime_event_sink))
    repository = InMemorySessionRepository()

    def run_spec_factory(environment_id: str) -> RunSpec:
        descriptor = agent.descriptor
        return RunSpec(
            agent_id=descriptor.agent_id,
            agent_version=descriptor.version,
            workflow_id=WORKFLOW_ID,
            workflow_version=WORKFLOW_VERSION,
            environment_id=environment_id,
            model_id=runtime.model_id,
            tool_names=runtime.toolset.names,
            prompt_version=PROMPT_VERSION,
            policy_version=runtime.policy_version,
        )

    def context_factory(
        actor_id: str, spec: RunSpec, session_id: str, session_revision: int
    ) -> RunContext:
        run_sink = event_sink
        if product_event_sink is not None:
            run_sink = CompositeEventSink(
                (
                    event_sink,
                    RuntimeProductEventProjector(session_id, product_event_sink),
                )
            )
        return new_run_context(
            runtime,
            actor_id,
            spec,
            run_sink,
            session_id=session_id,
            session_revision=session_revision,
        )

    sessions = FleetOpsSessionService(
        agent=agent,
        repository=repository,
        run_spec_factory=run_spec_factory,
        context_factory=context_factory,
        audit=audit,
        run_observer=session_run_observer,
    )
    return FleetOpsApplication(
        runtime=runtime,
        agent=agent,
        sessions=sessions,
        inventory=inventory,
        remote=remote,
        evidence=evidence,
        audit=audit,
        event_sink=event_sink,
        local_executor=local_executor,
        default_workspace_root=default_workspace_root,
    )


def new_fleetops_context(
    application: FleetOpsApplication,
    *,
    actor_id: str,
    spec: RunSpec,
    run_id: str | None = None,
) -> RunContext:
    return new_run_context(
        application.runtime,
        actor_id,
        spec,
        application.event_sink,
        run_id=run_id,
    )
