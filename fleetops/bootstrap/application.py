"""Explicit assembly for the governed FleetOps product application."""

from __future__ import annotations

from dataclasses import dataclass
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
from fleetops.application.services.inventory_service import (
    InventoryService,
    InventoryTargetResolver,
)
from fleetops.agents.fleetops.session_expiry import SessionExpiryCoordinator
from fleetops.application.ports.local_execution import LocalExecutionSettingsSnapshot
from fleetops.application.services.controlled_execution_service import ControlledExecutionService
from fleetops.application.services.deny_patterns import DenyPatternMatcher
from fleetops.application.services.policy_service import FleetOpsPolicy
from fleetops.application.services.run_audit import RunAuditService
from fleetops.application.services.skill_service import SkillService
from fleetops.application.services.local_process_service import LocalExecutionService
from fleetops.bootstrap.runtime import (
    BootstrapConfigurationError,
    RuntimeBundle,
    build_runtime,
    new_run_context,
)
from fleetops.config.agent_tools import load_agent_tool_config
from fleetops.config.application import EnvironmentProfile, FleetOpsSettings
from fleetops.config.application import SkillSettings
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
from fleetops.infrastructure.persistence.file_artifact import FileArtifactStore
from fleetops.infrastructure.attachments.service import AttachmentService
from fleetops.infrastructure.attachments.resolver import AttachmentResolver
from fleetops.llm.adapters.openai_compatible import OpenAICompatibleAdapter
from fleetops.infrastructure.remote.asyncssh_adapter import AsyncSSHRemoteAccess
from fleetops.infrastructure.credentials.file_store import FileCredentialStore
from fleetops.infrastructure.workspace.local_workspace import LocalWorkspace
from fleetops.infrastructure.session.sqlite import SQLiteSessionStore
from fleetops.infrastructure.web.httpx_adapter import HttpxWebAdapter
from fleetops.infrastructure.local.process_executor import WindowsLocalProcessDriver
from fleetops.infrastructure.shell.powershell_ast import PowerShellAstParser
from fleetops.interfaces.events import ProductEventSink, RuntimeProductEventProjector
from fleetops.llm.client import LLMClient
from fleetops.config.llm import LLMProfile
from fleetops.security.redaction import SecretRedactor
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.loader import ToolLoader
from fleetops.plugins.catalog import PluginCatalog
from fleetops.plugins.registry import PluginRegistry
from fleetops.plugins.audit import AuditPluginLifecycleObserver
from fleetops.config.plugins import load_plugin_settings
from fleetops.application.services.project_service import ProjectService
from fleetops.domain.project import ProjectAccessContext
from fleetops.agents.fleetops.agent_loop import completion_tool_spec
from fleetops.agents.fleetops.prompts import SYSTEM_PROMPT
from fleetops.llm.types import LLMMessage, LLMRole


@dataclass(frozen=True, slots=True)
class FleetOpsApplication:
    profile: EnvironmentProfile
    runtime: RuntimeBundle
    agent: FleetOpsAgent
    sessions: FleetOpsSessionService
    inventory: InventoryService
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
    model_profiles: tuple[LLMProfile, ...] = ()
    attachments: AttachmentService | None = None
    plugin_registry: PluginRegistry | None = None
    projects: ProjectService | None = None

    async def start(self) -> None:
        try:
            await self.session_store.initialize()
            if self.attachments is not None:
                await self.attachments.expire_staged()
            await self.skills.initialize()
            if self.plugin_registry is not None:
                await self.plugin_registry.initialize()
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
        if remaining_audit_issues:
            raise RuntimeError(
                "Local process audit finalization remains unhealthy after shutdown retry"
            )


def build_fleetops_application(
    llm: LLMClient,
    *,
    llm_clients: dict[str, LLMClient] | None = None,
    model_profiles: tuple[LLMProfile, ...] | None = None,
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
    inventory_record = YamlInventoryRepository(app_config.inventory_path).load()
    policy_config = load_policy_config(app_config.policy_path)
    requested_environment = environment_id or inventory_record.environment.id
    profile = EnvironmentProfile(
        environment_id=requested_environment,
        inventory_path=app_config.inventory_path.resolve(),
        policy_path=app_config.policy_path.resolve(),
        workspace_root=app_config.workspace_root.resolve(),
    )
    if profile.environment_id != inventory_record.environment.id:
        raise ValueError("Requested environment does not match Inventory")
    if policy_config.environment_id != profile.environment_id:
        raise ValueError("Policy environment does not match EnvironmentProfile")
    default_workspace_root = profile.workspace_root
    default_workspace_root.mkdir(parents=True, exist_ok=True)
    inventory = InventoryService(inventory_record)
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
    credentials = FileCredentialStore(app_config.credential_store_path)
    workspace = LocalWorkspace(default_workspace_root)
    web = HttpxWebAdapter()
    audit = JsonlAuditPort(app_config.audit_path)
    remote = AsyncSSHRemoteAccess(
        inventory,
        credentials,
        max_concurrent_hosts=runtime_config.max_concurrent_hosts,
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
    local_parser = PowerShellAstParser()
    local_driver = WindowsLocalProcessDriver(settings=local_execution_settings)
    local_execution = LocalExecutionService(
        local_driver, local_execution_settings, audit
    )
    policy = FleetOpsPolicy(
        inventory.environment_id,
        version=policy_config.version,
        allowed_actor_ids=policy_config.allowed_actor_ids,
        rules=policy_config.command_rules(),
        deny_matcher=remote_deny,
        local_deny_matcher=local_deny,
    )
    controlled_execution = ControlledExecutionService(
        remote, audit, inventory.inventory.machines[0].working_directory
    )
    agent_config = load_agent_tool_config(app_config.agent_config_path)
    tool_deps = ToolDependencies(
        inventory=inventory,
        remote_access=remote,
        controlled_execution=controlled_execution,
        local_execution=local_execution,
        local_deny_matcher=local_deny,
        workspace=workspace,
        artifacts=artifacts,
        web=web,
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
        lifecycle_observer=AuditPluginLifecycleObserver(audit),
    )
    plugin_registry.configure().freeze()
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
        InventoryTargetResolver(inventory),
        audit,
        artifacts,
        redactor,
        environment_id=inventory.environment_id,
        inventory=inventory,
        local_command_parser=local_parser,
        local_execution_settings=local_execution_settings,
        max_inline_output_bytes=context_config.max_packet_bytes,
        session_authorizer=FleetOpsSessionToolAuthorizer(session_store),
        tool_call_transitions=session_store,
        persistence=session_store,
        llm_clients=llm_clients,
        plugin_snapshots=tuple(item.as_dict() for item in plugin_registry.snapshots),
        plugin_instructions=tuple(
            {
                "plugin_id": plugin_id,
                "id": instruction.instruction_id,
                "text": instruction.text,
                "tool_names": instruction.tool_names,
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
    )
    _validate_fixed_context_capacity(
        assembler=agent.loop.assembler,
        registry=registry,
        runtime=runtime,
    )
    event_sink: EventSink = (
        BestEffortEventSink(JsonlEventSink(app_config.trace_path))
        if app_config.trace_enabled
        else DiscardEventSink()
    )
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
        )

    active_runs = ActiveRunRegistry()
    sessions = FleetOpsSessionService(
        agent=agent,
        store=session_store,
        run_spec_factory=run_spec_factory,
        context_factory=context_factory,
        default_workspace_root=default_workspace_root,
        artifacts=artifacts,
        inventory=inventory,
        active_runs=active_runs,
        attachment_resolver=attachment_resolver,
        model_ids=runtime.model_ids,
        redactor=redactor,
    )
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
        ),
    )
    return FleetOpsApplication(
        profile=profile,
        runtime=runtime,
        agent=agent,
        sessions=sessions,
        inventory=inventory,
        remote=remote,
        artifacts=artifacts,
        attachments=attachments,
        session_store=session_store,
        web=web,
        audit=audit,
        event_sink=event_sink,
        local_execution=local_execution,
        local_driver=local_driver,
        session_expiry=session_expiry,
        skills=skills,
        default_workspace_root=default_workspace_root,
        model_profiles=safe_profiles,
        plugin_registry=plugin_registry,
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


def _validate_fixed_context_capacity(
    *,
    assembler: FleetOpsContextAssembler,
    registry,
    runtime,
) -> None:
    """Reject a deployment whose static request prefix cannot fit a Tool model."""

    contributions: list[tuple[str, str, int]] = [
        (
            "fleetops.core",
            "system_prompt",
            assembler.fixed_input_tokens(
                (LLMMessage(role=LLMRole.SYSTEM, content=SYSTEM_PROMPT),), ()
            ),
        ),
        (
            "fleetops.core",
            "completion_tool",
            assembler.fixed_input_tokens((), (completion_tool_spec(),)),
        ),
    ]
    for registration in registry.snapshot().registrations:
        contributions.append((
            registration.owner_plugin_id,
            f"tool:{registration.definition.name}",
            assembler.fixed_input_tokens((), (registration.definition.to_llm_spec(),)),
        ))
    for instruction in runtime.plugin_instructions:
        contributions.append((
            str(instruction["plugin_id"]),
            f"instruction:{instruction['id']}",
            assembler.fixed_input_tokens(
                (LLMMessage(role=LLMRole.SYSTEM, content=str(instruction["text"])),), ()
            ),
        ))
    fixed_tokens = sum(item[2] for item in contributions)
    contribution_summary = ", ".join(
        f"{owner}/{component}={tokens}"
        for owner, component, tokens in sorted(contributions)
    )
    for model_id in runtime.model_ids:
        capabilities = runtime.runtime.llm_for(model_id).capabilities
        if not capabilities.tool_calling:
            continue
        usable_tokens = assembler.usable_input_tokens(
            context_window_tokens=capabilities.context_window_tokens,
        )
        if fixed_tokens >= usable_tokens:
            raise BootstrapConfigurationError(
                "Fixed LLM context exceeds usable input budget for "
                f"{model_id}: fixed={fixed_tokens}, usable={usable_tokens}; "
                f"contributors: {contribution_summary}"
            )
