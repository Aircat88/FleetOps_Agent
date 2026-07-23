"""Shared explicit Runtime assembly for Phase 0 and Phase 1."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from fleetops.agent_runtime.budgets import BudgetLimits, BudgetTracker
from fleetops.agent_runtime.events import EventSink
from fleetops.agent_runtime.run_context import RunContext, RunSpec
from fleetops.agent_runtime.runtime import AgentRuntime
from fleetops.agent_runtime.tools.catalog import ToolCatalog, ToolsetSnapshot
from fleetops.agent_runtime.tools.types import ToolRegistration
from fleetops.agent_runtime.workflow.runner import WorkflowRunner
from fleetops.application.ports.audit import AuditPort
from fleetops.application.ports.evidence import EvidencePort
from fleetops.application.ports.policy import PolicyEvaluator
from fleetops.application.ports.redaction import Redactor
from fleetops.application.ports.target_resolver import TargetResolver
from fleetops.application.services.tool_executor import ToolExecutor
from fleetops.application.services.tool_gateway import ToolGateway
from fleetops.config.llm import LLMSettings
from fleetops.config.runtime import RuntimeSettings
from fleetops.llm.adapters.openai_compatible import OpenAICompatibleAdapter
from fleetops.llm.client import LLMClient
from fleetops.llm.types import ModelCapabilities


class BootstrapConfigurationError(ValueError):
    """Raised before any run starts when frozen components disagree."""


@dataclass(frozen=True, slots=True)
class RuntimeBundle:
    runtime: AgentRuntime
    catalog: ToolCatalog
    toolset: ToolsetSnapshot
    limits: BudgetLimits
    model_id: str
    model_capabilities: ModelCapabilities
    policy_version: str


def build_deepseek_llm(settings: LLMSettings) -> LLMClient:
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
    registrations: Iterable[ToolRegistration],
    policy: PolicyEvaluator,
    targets: TargetResolver,
    audit: AuditPort,
    evidence: EvidencePort,
    redactor: Redactor,
) -> RuntimeBundle:
    frozen_registrations = tuple(registrations)
    catalog = ToolCatalog(item.definition for item in frozen_registrations)
    toolset = catalog.snapshot()
    handlers = {item.definition.name: item.handler for item in frozen_registrations}
    if tuple(sorted(handlers)) != toolset.names:
        raise BootstrapConfigurationError(
            "Tool definitions and handler bindings do not match"
        )
    executor = ToolExecutor(
        handlers,
        max_concurrent_tools=runtime_settings.max_concurrent_tools,
    )
    gateway = ToolGateway(
        catalog,
        executor,
        policy,
        targets,
        audit,
        evidence,
        redactor,
    )
    runtime = AgentRuntime(WorkflowRunner(), llm, gateway)
    limits = runtime_settings.to_budget_limits()
    return RuntimeBundle(
        runtime=runtime,
        catalog=catalog,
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
    )
