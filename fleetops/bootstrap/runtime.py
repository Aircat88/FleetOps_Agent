"""Shared explicit Runtime and LLM assembly."""

from __future__ import annotations

from dataclasses import dataclass

from fleetops.agent_runtime.budgets import BudgetLimits, BudgetTracker
from fleetops.agent_runtime.events import EventSink
from fleetops.agent_runtime.run_context import RunContext, RunSpec
from fleetops.agent_runtime.runtime import AgentRuntime
from fleetops.agent_runtime.workflow.runner import WorkflowRunner
from fleetops.application.ports.audit import AuditPort
from fleetops.application.ports.artifact import ArtifactStore
from fleetops.application.ports.local_execution import (
    LocalCommandParserPort,
    LocalExecutionSettingsSnapshot,
)
from fleetops.application.ports.policy import PolicyEvaluator
from fleetops.application.services.action_plan_service import ActionPlanService, ApprovalService
from fleetops.application.services.approval_service import PersistentApprovalService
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
from fleetops.tools.core.runtime import ToolRuntime
from fleetops.tools.core.types import SessionToolAuthorizer
from fleetops.agents.fleetops.tool_calls import ToolCallTransitionPort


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


def build_llm_client(settings: LLMSettings) -> LLMClient:
    from openai import AsyncOpenAI

    capabilities = ModelCapabilities(
        tool_calling=settings.tool_calling,
        provider_structured_output=settings.provider_structured_output,
        streaming=settings.streaming,
        context_window_tokens=settings.context_window_tokens,
    )
    client = AsyncOpenAI(
        api_key=settings.api_key.get_secret_value(),
        base_url=settings.base_url,
        timeout=settings.timeout_seconds,
    )
    return OpenAICompatibleAdapter(
        client=client,
        model=settings.model,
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
    session_authorizer: SessionToolAuthorizer | None = None,
    tool_call_transitions: ToolCallTransitionPort | None = None,
    approvals: ApprovalService | PersistentApprovalService | None = None,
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
        ),
        action_plans=ActionPlanService(),
        approvals=approvals or ApprovalService(),
        session_authorizer=session_authorizer,
        tool_call_transitions=tool_call_transitions,
    )
    runtime = AgentRuntime(
        WorkflowRunner(),
        llm,
        min_llm_start_seconds=runtime_settings.min_llm_start_seconds,
        finalization_reserve_seconds=runtime_settings.finalization_reserve_seconds,
        provider_timeout_seconds=runtime_settings.provider_timeout_seconds,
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
) -> RunContext:
    if run_spec.model_id != bundle.model_id:
        raise BootstrapConfigurationError("RunSpec model does not match runtime")
    if run_spec.tool_names != bundle.toolset.names:
        raise BootstrapConfigurationError("RunSpec tools do not match runtime")
    if run_spec.policy_version != bundle.policy_version:
        raise BootstrapConfigurationError("RunSpec policy does not match runtime")
    return RunContext.create(
        actor_id=actor_id,
        spec=run_spec,
        budget=BudgetTracker(bundle.limits),
        event_sink=event_sink,
        run_id=run_id,
        session_id=session_id,
        session_revision=session_revision,
    )
