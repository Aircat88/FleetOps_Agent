"""Shared explicit Runtime and LLM assembly."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from fleetops.agent_runtime.budgets import BudgetLimits, BudgetTracker
from fleetops.agent_runtime.events import EventSink
from fleetops.agent_runtime.run_context import RunContext, RunSpec
from fleetops.domain.project import ProjectAccessContext
from fleetops.domain.remote_scope import RemoteScopeContext
from fleetops.agent_runtime.runtime import AgentRuntime
from fleetops.application.ports.audit import AuditPort
from fleetops.application.ports.artifact import ArtifactStore
from fleetops.application.ports.local_execution import (
    LocalCommandParserPort,
    LocalExecutionSettingsSnapshot,
)
from fleetops.application.services.verification_catalog import VerificationCatalog
from fleetops.application.ports.policy import PolicyEvaluator
from fleetops.application.services.capability_analysis import (
    FleetOpsPermissionRequestFactory,
)
from fleetops.application.services.inventory_service import InventoryService
from fleetops.infrastructure.shell.tree_sitter_bash import TreeSitterBashParser
from fleetops.application.ports.redaction import Redactor
from fleetops.application.ports.target_resolver import TargetResolver
from fleetops.config.llm import LLMSettings
from fleetops.config.runtime import RuntimeSettings
from fleetops.llm.adapters.openai_compatible import OpenAICompatibleAdapter
from fleetops.llm.client import LLMClient
from fleetops.llm.types import ModelCapabilities
from fleetops.tools.core.registry import ToolRegistry, ToolsetSnapshot
from fleetops.domain.tool_contract import ToolContractSnapshot
from fleetops.tools.core.runtime import ToolRuntime
from fleetops.tools.core.types import SessionToolAuthorizer
from fleetops.agents.fleetops.tool_calls import ToolCallTransitionPort
from fleetops.application.ports.plugin import PluginAvailabilityPort


class BootstrapConfigurationError(ValueError):
    """Raised before any run starts when frozen components disagree."""


@dataclass(frozen=True, slots=True)
class RuntimeBundle:
    runtime: AgentRuntime
    tools: ToolRuntime
    registry: ToolRegistry
    toolset: ToolsetSnapshot
    limits: BudgetLimits
    model_id: str
    model_capabilities: ModelCapabilities
    policy_version: str
    model_ids: tuple[str, ...]
    tool_snapshot: tuple[ToolContractSnapshot, ...]
    plugin_snapshots: tuple[dict[str, object], ...] = ()
    plugin_instructions: tuple[dict[str, object], ...] = ()


def build_llm_client(settings: LLMSettings, *, profile_id: str | None = None) -> LLMClient:
    from openai import AsyncOpenAI

    capabilities = ModelCapabilities(
        tool_calling=settings.tool_calling,
        provider_structured_output=settings.provider_structured_output,
        streaming=True,
        context_window_tokens=settings.context_window_tokens,
        max_output_tokens=settings.max_output_tokens,
        attachments=settings.attachments,
        input_text=settings.input_text,
        input_image=settings.input_image,
        input_pdf=settings.input_pdf,
        input_audio=settings.input_audio,
        provider_file_api=settings.provider_file_api,
        accepted_mime_types=settings.accepted_mime_types,
        attachment_transports=settings.attachment_transports,
    )
    client = AsyncOpenAI(
        api_key=settings.api_key.get_secret_value(),
        base_url=settings.base_url,
        timeout=settings.timeout_seconds,
        # FleetOps owns retry timing, budgets, and audit events. SDK retries here
        # would multiply each governed attempt into several hidden HTTP calls.
        max_retries=0,
    )
    return OpenAICompatibleAdapter(
        client=client,
        model=settings.model,
        profile_id=profile_id,
        capabilities=capabilities,
    )


def build_runtime(
    llm: LLMClient,
    runtime_settings: RuntimeSettings,
    registry: ToolRegistry,
    policy: PolicyEvaluator,
    targets: TargetResolver,
    audit: AuditPort,
    artifacts: ArtifactStore,
    redactor: Redactor,
    *,
    environment_id: str,
    inventory: InventoryService | None = None,
    local_command_parser: LocalCommandParserPort | None = None,
    local_execution_settings: LocalExecutionSettingsSnapshot | None = None,
    verification_catalog: VerificationCatalog | None = None,
    max_inline_output_bytes: int = 16 * 1024,
    session_authorizer: SessionToolAuthorizer | None = None,
    tool_call_transitions: ToolCallTransitionPort | None = None,
    persistence: object | None = None,
    llm_clients: Mapping[str, LLMClient] | None = None,
    plugin_snapshots: tuple[dict[str, object], ...] = (),
    plugin_instructions: tuple[dict[str, object], ...] = (),
    plugin_availability: PluginAvailabilityPort | None = None,
) -> RuntimeBundle:
    toolset = registry.snapshot()
    tools = ToolRuntime(
        registry,
        policy,
        targets,
        audit,
        artifacts,
        redactor,
        environment_id=environment_id,
        max_concurrent_tools=runtime_settings.max_concurrent_tools,
        permission_requests=FleetOpsPermissionRequestFactory(
            TreeSitterBashParser(),
            policy_version=policy.version,
            inventory=inventory,
            local_command_parser=local_command_parser,
            local_execution_settings=local_execution_settings,
            verification_catalog=verification_catalog,
        ),
        max_inline_output_bytes=max_inline_output_bytes,
        session_authorizer=session_authorizer,
        tool_call_transitions=tool_call_transitions,
        persistence=persistence,
        plugin_availability=plugin_availability,
    )
    clients = llm_clients if llm_clients is not None else {llm.model_id: llm}
    if clients and llm.model_id not in clients and llm.model_id != "__model_configuration_required__":
        raise BootstrapConfigurationError("Default LLM is absent from the model registry")
    runtime = AgentRuntime(
        None,
        llm,
        min_llm_start_seconds=runtime_settings.min_llm_start_seconds,
        finalization_reserve_seconds=runtime_settings.finalization_reserve_seconds,
        provider_timeout_seconds=runtime_settings.provider_timeout_seconds,
        llm_clients=clients,
    )
    limits = runtime_settings.to_budget_limits()
    return RuntimeBundle(
        runtime=runtime,
        tools=tools,
        registry=registry,
        toolset=toolset,
        limits=limits,
        model_id=llm.model_id,
        model_capabilities=llm.capabilities,
        policy_version=policy.version,
        model_ids=tuple(clients),
        tool_snapshot=toolset.contracts,
        plugin_snapshots=plugin_snapshots,
        plugin_instructions=plugin_instructions,
    )


def new_run_context(
    bundle: RuntimeBundle,
    actor_id: str,
    run_spec: RunSpec,
    event_sink: EventSink,
    *,
    run_id: str | None = None,
    session_id: str | None = None,
    session_revision: int | None = None,
    project_access: ProjectAccessContext | None = None,
    remote_scope: RemoteScopeContext | None = None,
) -> RunContext:
    try:
        bundle.runtime.llm_for(run_spec.model_id)
    except Exception as exc:
        raise BootstrapConfigurationError("RunSpec model is not registered") from exc
    expected_tool_snapshot = bundle.tool_snapshot
    if remote_scope is not None and not remote_scope.machine_ids:
        expected_tool_snapshot = tuple(
            contract for contract in bundle.tool_snapshot
            if contract.name != "remote_execute"
        )
    if run_spec.tool_snapshot != expected_tool_snapshot:
        raise BootstrapConfigurationError("RunSpec Tool contract does not match runtime")
    if run_spec.policy_version != bundle.policy_version:
        raise BootstrapConfigurationError("RunSpec policy does not match runtime")
    if run_spec.plugin_snapshot != bundle.plugin_snapshots:
        raise BootstrapConfigurationError("RunSpec plugins do not match runtime")
    if run_spec.plugin_instructions != bundle.plugin_instructions:
        raise BootstrapConfigurationError("RunSpec plugin instructions do not match runtime")
    if project_access is not None:
        snapshot = run_spec.project_snapshot
        if snapshot != {
            "project_id": project_access.project_id,
            "workspace_root": project_access.workspace_root,
            "project_revision": project_access.scope_revision,
        }:
            raise BootstrapConfigurationError("RunSpec project snapshot does not match access context")
    return RunContext.create(
        actor_id=actor_id,
        spec=run_spec,
        budget=BudgetTracker(bundle.limits),
        event_sink=event_sink,
        run_id=run_id,
        session_id=session_id,
        session_revision=session_revision,
        project_access=project_access,
        remote_scope=remote_scope,
    )
