"""Explicit assembly for the governed FleetOps product application."""

from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Mapping
from pathlib import Path

from fleetops.agent_runtime.events import CompositeEventSink, EventSink
from fleetops.agent_runtime.run_context import RunContext, RunSpec
from fleetops.agents.fleetops.agent import FleetOpsAgent
from fleetops.agents.fleetops.active_runs import ActiveRunRegistry
from fleetops.agents.fleetops.context import FleetOpsContextAssembler
from fleetops.agents.fleetops.prompts import PROMPT_VERSION
from fleetops.agents.fleetops.session_service import (
    FleetOpsSessionService,
    SessionRunObserver,
)
from fleetops.agents.fleetops.permission import FleetOpsSessionToolAuthorizer
from fleetops.agents.fleetops.workflow import WORKFLOW_ID, WORKFLOW_VERSION
from fleetops.application.services.managed_host_service import (
    ManagedHostService,
    ManagedHostTargetResolver,
)
from fleetops.agents.fleetops.session_expiry import SessionExpiryCoordinator
from fleetops.application.ports.local_execution import LocalExecutionSettingsSnapshot
from fleetops.application.services.deny_patterns import DenyPatternMatcher
from fleetops.application.services.policy_service import FleetOpsPolicy
from fleetops.application.services.run_audit import RunAuditService
from fleetops.application.services.skill_service import SkillService
from fleetops.application.services.local_process_service import LocalExecutionService
from fleetops.application.services.verification_catalog import VerificationCatalog
from fleetops.application.ports.search import SearchPort
from fleetops.application.ports.lsp import LspPort
from fleetops.bootstrap.runtime import (
    BootstrapConfigurationError,
    RuntimeBundle,
    build_runtime,
    new_run_context,
)
from fleetops.config.agent_tools import load_agent_tool_config
from fleetops.config.application import EnvironmentProfile, FleetOpsSettings
from fleetops.config.application import SkillSettings
from fleetops.config.search import SearchSettings
from fleetops.config.lsp import LspSettings
from fleetops.config.policy import load_deny_patterns, load_policy_config
from fleetops.config.context import ContextSettings
from fleetops.config.runtime import RuntimeSettings
from fleetops.infrastructure.audit.jsonl import JsonlAuditPort
from fleetops.infrastructure.observability.event_sinks import (
    BestEffortEventSink,
    DiscardEventSink,
    JsonlEventSink,
)
from fleetops.infrastructure.persistence.file_artifact import FileArtifactStore
from fleetops.infrastructure.attachments.service import AttachmentService
from fleetops.infrastructure.attachments.resolver import AttachmentResolver
from fleetops.llm.adapters.openai_compatible import OpenAICompatibleAdapter
from fleetops.infrastructure.remote.asyncssh_adapter import AsyncSSHRemoteAccess
from fleetops.infrastructure.remote.remote_workspace import ScopedRemoteWorkspaceResolver
from fleetops.infrastructure.credentials.windows_secure_store import WindowsSecureCredentialStore
from fleetops.infrastructure.workspace.local_workspace import LocalWorkspace
from fleetops.infrastructure.session.sqlite import SQLiteSessionStore
from fleetops.infrastructure.session.memory_review_source import SessionMemoryReviewSource
from fleetops.infrastructure.web.httpx_adapter import HttpxWebAdapter
from fleetops.infrastructure.search.brave_adapter import BraveSearchAdapter, DisabledSearchAdapter
from fleetops.infrastructure.lsp.manager import LspManager
from fleetops.infrastructure.local.process_executor import WindowsLocalProcessDriver
from fleetops.infrastructure.shell.powershell_ast import PowerShellAstParser
from fleetops.interfaces.events import ProductEventSink, RuntimeProductEventProjector
from fleetops.context.event_delivery import RuntimeEventOutbox, RuntimeEventOutboxSink
from fleetops.llm.client import LLMClient
from fleetops.config.llm import LLMProfile
from fleetops.model_configuration.service import ModelConfigurationService, ModelRuntimeRegistry
from fleetops.security.redaction import SecretRedactor
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.loader import ToolLoader
from fleetops.plugins.catalog import PluginCatalog
from fleetops.plugins.registry import PluginRegistry
from fleetops.plugins.contracts import CoreServiceBinding
from fleetops.plugins.memory.module import MEMORY_REVIEW_SOURCE, MEMORY_SELECTOR_LLM
from fleetops.plugins.knowledge.module import KNOWLEDGE_AUDIT, KNOWLEDGE_MODEL_CONFIGURATION, KNOWLEDGE_SOURCE
from fleetops.infrastructure.knowledge.source_adapter import ManagedKnowledgeSource
from fleetops.plugins.audit import AuditPluginLifecycleObserver
from fleetops.config.plugins import load_plugin_settings
from fleetops.application.services.project_service import ProjectService
from fleetops.domain.project import ProjectAccessContext
from fleetops.application.managed_host_contracts import (
    HostReachability,
    Phase10ApiErrorCode,
    ServerScopeSnapshot,
)
from fleetops.domain.remote_scope import RemoteScopeContext


@dataclass(frozen=True, slots=True)
class FleetOpsApplication:
    profile: EnvironmentProfile
    runtime: RuntimeBundle
    agent: FleetOpsAgent
    sessions: FleetOpsSessionService
    inventory: object | None
    remote: AsyncSSHRemoteAccess
    artifacts: FileArtifactStore
    session_store: SQLiteSessionStore
    web: HttpxWebAdapter
    audit: JsonlAuditPort
    event_sink: EventSink
    local_execution: LocalExecutionService
    local_driver: WindowsLocalProcessDriver
    session_expiry: SessionExpiryCoordinator
    skills: SkillService
    default_workspace_root: Path
    managed_hosts: ManagedHostService | None = None
    search: SearchPort | None = None
    lsp: LspPort | None = None
    model_profiles: tuple[LLMProfile, ...] = ()
    attachments: AttachmentService | None = None
    plugin_registry: PluginRegistry | None = None
    projects: ProjectService | None = None
    event_outbox: RuntimeEventOutbox | None = None
    model_configuration: ModelConfigurationService | None = None
    model_runtime_registry: ModelRuntimeRegistry | None = None
    redactor: SecretRedactor | None = None

    async def start(self) -> None:
        try:
            await self.session_store.initialize()
            if self.attachments is not None:
                await self.attachments.expire_staged()
            await self.skills.initialize()
            if self.plugin_registry is not None:
                await self.plugin_registry.initialize()
            if self.event_outbox is not None:
                await self.event_outbox.start()
            await self.session_store.recover_orphaned_runs()
            await self.session_expiry.start()
        except BaseException:
            try:
                await self.close()
            except BaseException:
                pass
            raise

    async def close(self) -> None:
        await self.sessions.stop_accepting()
        await self.session_expiry.close()
        await self.sessions.cancel_active_runs()
        remaining_audit_issues = ()
        try:
            if self.agent is not None:
                await self.agent.close()
            if self.event_outbox is not None:
                await self.event_outbox.drain()
            if self.plugin_registry is not None:
                await self.plugin_registry.close()
            await self.local_execution.cleanup_all()
            remaining_audit_issues = await self.local_execution.health_issues()
            for _ in range(3):
                if not remaining_audit_issues:
                    break
                remaining_audit_issues = (
                    await self.local_execution.retry_audit_finalizations()
                )
        finally:
            await self.remote.close()
            await self.web.close()
            if self.search is not None:
                await self.search.close()
            if self.lsp is not None:
                await self.lsp.close()
        if remaining_audit_issues:
            raise RuntimeError(
                "Local process audit finalization remains unhealthy after shutdown retry"
            )


def build_fleetops_application(
    llm: LLMClient,
    *,
    llm_clients: Mapping[str, LLMClient] | None = None,
    model_profiles: tuple[LLMProfile, ...] | None = None,
    model_runtime_registry: ModelRuntimeRegistry | None = None,
    model_configuration: ModelConfigurationService | None = None,
    runtime_settings: RuntimeSettings | None = None,
    context_settings: ContextSettings | None = None,
    application_settings: FleetOpsSettings | None = None,
    redaction_secrets: tuple[str, ...] = (),
    product_event_sink: ProductEventSink | None = None,
    runtime_event_sink: EventSink | None = None,
    session_run_observer: SessionRunObserver | None = None,
    environment_id: str | None = None,
    plugin_catalog: PluginCatalog | None = None,
    plugin_configs: dict[str, object] | None = None,
) -> FleetOpsApplication:
    runtime_config = runtime_settings or RuntimeSettings()
    context_config = context_settings or ContextSettings()
    app_config = application_settings or FleetOpsSettings()
    policy_config = load_policy_config(app_config.policy_path)
    requested_environment = environment_id or policy_config.environment_id
    profile = EnvironmentProfile(
        environment_id=requested_environment,
        policy_path=app_config.policy_path.resolve(),
        workspace_root=app_config.workspace_root.resolve(),
    )
    if policy_config.environment_id != profile.environment_id:
        raise ValueError("Requested environment does not match policy configuration")
    default_workspace_root = profile.workspace_root
    default_workspace_root.mkdir(parents=True, exist_ok=True)
    session_store = SQLiteSessionStore(app_config.session_db_path)
    skills = SkillService(
        session_store,
        root=app_config.skills_root,
        limits=SkillSettings().limits(),
    )
    artifacts = FileArtifactStore(
        app_config.artifact_root, metadata_index=session_store
    )
    attachments = AttachmentService(
        app_config.attachment_root,
        session_store,
    )
    attachment_resolver = AttachmentResolver(attachments)
    # LLM clients are assembled before the managed AttachmentStore in the
    # server entrypoint.  Bind the resolver here so every provider request
    # resolves attachment IDs through the same actor-scoped store.
    for client in (llm, *(llm_clients or {}).values()):
        if isinstance(client, OpenAICompatibleAdapter):
            client.configure_attachment_resolver(attachment_resolver)
    credentials = WindowsSecureCredentialStore(app_config.secure_credential_root)
    managed_hosts = ManagedHostService(session_store, credentials)
    search_settings = SearchSettings()
    search: SearchPort = (
        BraveSearchAdapter(search_settings, credentials)
        if search_settings.provider == "brave" else DisabledSearchAdapter()
    )
    lsp_settings = LspSettings()
    lsp: LspPort = LspManager(lsp_settings)
    verification_catalog = VerificationCatalog()
    workspace = LocalWorkspace(default_workspace_root)
    web = HttpxWebAdapter()
    audit = JsonlAuditPort(app_config.audit_path)
    remote = AsyncSSHRemoteAccess(
        managed_hosts,
        credentials,
        max_concurrent_hosts=runtime_config.max_concurrent_hosts,
        on_host_key_mismatch=lambda machine_id, observed: managed_hosts.record_connection_test(
            machine_id, reachability=HostReachability.REACHABLE,
            observed_key=observed, latency_ms=None,
            safe_error_code=Phase10ApiErrorCode.HOST_KEY_MISMATCH,
        ),
    )
    deny_patterns = load_deny_patterns(app_config.deny_patterns_path)
    remote_deny = DenyPatternMatcher.from_config(deny_patterns, target="remote")
    local_deny = DenyPatternMatcher.from_config(deny_patterns, target="local")
    local_execution_settings = LocalExecutionSettingsSnapshot(
        observe_window_ms=app_config.local_observe_window_ms,
        global_timeout_ms=app_config.local_global_timeout_ms,
        pending_output_limit_chars=app_config.local_pending_output_limit_chars,
        tail_output_limit_chars=app_config.local_tail_output_limit_chars,
        doom_loop_threshold=app_config.local_doom_loop_threshold,
        termination_grace_ms=app_config.local_termination_grace_ms,
    )
    remote_workspaces = ScopedRemoteWorkspaceResolver(remote, managed_hosts)
    local_parser = PowerShellAstParser()
    local_driver = WindowsLocalProcessDriver(settings=local_execution_settings)
    local_execution = LocalExecutionService(
        local_driver, local_execution_settings, audit
    )
    policy = FleetOpsPolicy(
        profile.environment_id,
        version=policy_config.version,
        allowed_actor_ids=policy_config.allowed_actor_ids,
        rules=policy_config.command_rules(),
        deny_matcher=remote_deny,
        local_deny_matcher=local_deny,
    )
    agent_config = load_agent_tool_config(app_config.agent_config_path)
    tool_deps = ToolDependencies(
        inventory=None,
        remote_access=remote,
        local_execution=local_execution,
        local_deny_matcher=local_deny,
        workspace=workspace,
        remote_workspaces=remote_workspaces,
        artifacts=artifacts,
        web=web,
        search=search,
        verification_catalog=verification_catalog,
        lsp=lsp,
        lsp_max_source_bytes=lsp_settings.max_source_bytes,
        task_records=session_store,
        skills=skills,
    )
    plugin_settings = load_plugin_settings(app_config.plugin_config_path)
    configured_plugins = (
        plugin_configs
        if plugin_configs is not None
        else {item.plugin_id: item.config for item in plugin_settings.plugins}
    )
    plugin_registry = PluginRegistry(
        plugin_catalog or PluginCatalog(),
        configs=configured_plugins,
        data_root=app_config.app_data_root / "plugins",
        core_services=(CoreServiceBinding(
            MEMORY_SELECTOR_LLM, llm, "fleetops.runtime.default-llm", "1.0.0",
        ), CoreServiceBinding(
            MEMORY_REVIEW_SOURCE, SessionMemoryReviewSource(session_store),
            "fleetops.session.sqlite-review-source", "1.0.0",
        ), CoreServiceBinding(
            KNOWLEDGE_SOURCE,
            ManagedKnowledgeSource(attachments, app_config.app_data_root / "plugins" / "knowledge"),
            "fleetops.attachments.managed-knowledge-source", "1.0.0",
        ), CoreServiceBinding(
            KNOWLEDGE_MODEL_CONFIGURATION, model_configuration,
            "fleetops.model-configuration", "1.0.0",
        ), CoreServiceBinding(
            KNOWLEDGE_AUDIT, audit,
            "fleetops.audit.jsonl", "1.0.0",
        ),),
        lifecycle_observer=AuditPluginLifecycleObserver(audit),
    )
    plugin_registry.configure().freeze()
    event_outbox = RuntimeEventOutbox(
        plugin_registry.event_subscribers, store=session_store
    )
    registry = ToolLoader().load(
        agent_config.tools, tool_deps,
        plugin_tools=plugin_registry.tool_contributions,
        plugin_resolution_hashes={
            item.plugin_id: item.resolution_hash for item in plugin_registry.snapshots
        },
    )
    if any(not item.read_only for item in registry.snapshot().definitions):
        if not policy_config.has_write_approval_rule:
            raise ValueError("Write Tool requires an approval-required policy rule")
    redactor = SecretRedactor(redaction_secrets)
    runtime = build_runtime(
        llm,
        runtime_config,
        registry,
        policy,
        ManagedHostTargetResolver(managed_hosts),
        audit,
        artifacts,
        redactor,
        environment_id=profile.environment_id,
        inventory=None,
        local_command_parser=local_parser,
        local_execution_settings=local_execution_settings,
        verification_catalog=verification_catalog,
        max_inline_output_bytes=context_config.max_packet_bytes,
        session_authorizer=FleetOpsSessionToolAuthorizer(
            session_store, managed_hosts=managed_hosts
        ),
        tool_call_transitions=session_store,
        persistence=session_store,
        llm_clients=(model_runtime_registry if model_runtime_registry is not None else llm_clients),
        plugin_snapshots=tuple(item.as_dict() for item in plugin_registry.snapshots),
        plugin_instructions=tuple(
            {
                "plugin_id": plugin_id,
                "id": instruction.instruction_id,
                "text": instruction.text,
                "tool_names": instruction.tool_names,
                "prompt": instruction.audit_payload(),
            }
            for plugin_id, instruction in plugin_registry.instructions
        ),
        plugin_availability=plugin_registry,
    )
    agent = FleetOpsAgent.create(
        runtime=runtime.runtime,
        tools=runtime.tools,
        tool_names=runtime.toolset.names,
        tool_registry=registry,
        assembler=FleetOpsContextAssembler(context_config),
        run_audit=RunAuditService(audit),
        session_store=session_store,
        skills=skills,
        artifacts=artifacts,
        context_contributors=plugin_registry.context_contributors,
    )
    _validate_context_budget_configuration(
        assembler=agent.loop.assembler,
        runtime=runtime,
    )
    event_sink: EventSink = (
        BestEffortEventSink(JsonlEventSink(app_config.trace_path))
        if app_config.trace_enabled
        else DiscardEventSink()
    )
    event_sink = CompositeEventSink((
        event_sink, BestEffortEventSink(RuntimeEventOutboxSink(event_outbox)),
    ))
    if runtime_event_sink is not None:
        event_sink = CompositeEventSink((event_sink, runtime_event_sink))
    def run_spec_factory(environment_id: str) -> RunSpec:
        if environment_id != profile.environment_id:
            raise ValueError("Run environment does not match EnvironmentProfile")
        descriptor = agent.descriptor
        return RunSpec(
            agent_id=descriptor.agent_id,
            agent_version=descriptor.version,
            workflow_id=WORKFLOW_ID,
            workflow_version=WORKFLOW_VERSION,
            environment_id=environment_id,
            model_id=runtime.model_id,
            tool_snapshot=runtime.toolset.contracts,
            prompt_version=PROMPT_VERSION,
            policy_version=runtime.policy_version,
            plugin_snapshot=runtime.plugin_snapshots,
            plugin_instructions=runtime.plugin_instructions,
        )

    def context_factory(
        actor_id: str,
        spec: RunSpec,
        session_id: str,
        session_revision: int,
        run_id: str,
        project_access: ProjectAccessContext,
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
            run_id=run_id,
            session_id=session_id,
            session_revision=session_revision,
            project_access=project_access,
            remote_scope=_remote_scope_from_snapshot(spec.server_scope_snapshot),
        )

    active_runs = ActiveRunRegistry()
    sessions = FleetOpsSessionService(
        agent=agent,
        store=session_store,
        run_spec_factory=run_spec_factory,
        context_factory=context_factory,
        default_workspace_root=default_workspace_root,
        artifacts=artifacts,
        inventory=None,
        managed_hosts=managed_hosts,
        active_runs=active_runs,
        attachment_resolver=attachment_resolver,
        model_ids=runtime.model_ids,
        model_default=(model_runtime_registry.default_profile_id if model_runtime_registry is not None else None),
        model_available=(model_runtime_registry.is_routable_chat_profile if model_runtime_registry is not None else None),
        run_model_snapshot=(model_configuration.record_run_snapshot if model_configuration is not None else None),
        redactor=redactor,
    )
    sessions.set_scope_disconnector(remote.disconnect)
    managed_hosts.set_project_scope_change_handler(sessions)
    session_expiry = SessionExpiryCoordinator(
        sessions,
        scan_interval_seconds=app_config.session_expiry_scan_seconds,
    )
    safe_profiles = model_profiles or (
        LLMProfile(
            profile_id=runtime.model_id,
            model_id=runtime.model_id,
            provider_id="openai_compatible",
            provider_label="OpenAI Compatible",
            label=runtime.model_id,
            is_default=True,
            request_model_id=runtime.model_id,
        ),
    )
    return FleetOpsApplication(
        profile=profile,
        runtime=runtime,
        agent=agent,
        sessions=sessions,
        inventory=None,
        managed_hosts=managed_hosts,
        remote=remote,
        artifacts=artifacts,
        attachments=attachments,
        session_store=session_store,
        web=web,
        search=search,
        lsp=lsp,
        audit=audit,
        event_sink=event_sink,
        local_execution=local_execution,
        local_driver=local_driver,
        session_expiry=session_expiry,
        skills=skills,
        default_workspace_root=default_workspace_root,
        model_profiles=safe_profiles,
        model_configuration=model_configuration,
        model_runtime_registry=model_runtime_registry,
        redactor=redactor,
        plugin_registry=plugin_registry,
        event_outbox=event_outbox,
        projects=ProjectService(
            session_store,
            artifacts=artifacts,
            sweep_attachment_blobs=attachments.sweep_blobs,
        ),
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


def _remote_scope_from_snapshot(value: dict[str, object] | None) -> RemoteScopeContext | None:
    if value is None:
        return None
    snapshot = ServerScopeSnapshot.model_validate(value)
    return RemoteScopeContext(
        revision=snapshot.revision,
        source_project_scope_revision=snapshot.source_project_scope_revision,
        machine_ids=snapshot.machine_ids,
        machines=tuple(item.model_dump(mode="json") for item in snapshot.machines),
    )


def _validate_context_budget_configuration(
    *,
    assembler: FleetOpsContextAssembler,
    runtime,
) -> None:
    """Fail startup only for an invalid per-model budget configuration.

    Request-specific fixed prefixes are projected and bounded at admission time;
    rejecting the application for a broad tool registry would make compaction
    unavailable on otherwise valid small-context models.
    """

    for model_id in runtime.model_ids:
        capabilities = runtime.runtime.llm_for(model_id).capabilities
        try:
            assembler.context_budget(
                context_window_tokens=capabilities.context_window_tokens,
                model_max_output_tokens=capabilities.max_output_tokens,
            )
        except ValueError as exc:
            raise BootstrapConfigurationError(
                f"context_budget_invalid for {model_id}"
            ) from exc
