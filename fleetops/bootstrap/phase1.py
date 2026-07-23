"""The explicit Phase 1 application assembly path."""

from __future__ import annotations

from dataclasses import dataclass

from fleetops.agent_runtime.events import EventSink
from fleetops.agent_runtime.run_context import RunContext, RunSpec
from fleetops.agents.fleetops.agent import FleetOpsAgent
from fleetops.agents.fleetops.phase1_context import FleetOpsContextAssembler
from fleetops.application.services.diagnosis_audit import DiagnosisAuditService
from fleetops.application.services.inventory_service import (
    InventoryService,
    InventoryTargetResolver,
)
from fleetops.application.services.read_only_policy import Phase1ReadOnlyPolicy
from fleetops.bootstrap.runtime import RuntimeBundle, build_runtime, new_run_context
from fleetops.capabilities.builtin.linux import linux_registrations
from fleetops.config.context import ContextSettings
from fleetops.config.phase1 import Phase1Settings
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
from fleetops.llm.client import LLMClient
from fleetops.security.redaction import SecretRedactor


@dataclass(frozen=True, slots=True)
class Phase1Bundle:
    runtime: RuntimeBundle
    agent: FleetOpsAgent
    inventory: InventoryService
    remote: AsyncSSHRemoteAccess
    evidence: FileEvidencePort
    audit: JsonlAuditPort
    event_sink: EventSink

    async def close(self) -> None:
        await self.remote.close()


def build_phase1_bundle(
    llm: LLMClient,
    *,
    runtime_settings: RuntimeSettings | None = None,
    context_settings: ContextSettings | None = None,
    phase1_settings: Phase1Settings | None = None,
    redaction_secrets: tuple[str, ...] = (),
) -> Phase1Bundle:
    runtime_config = runtime_settings or RuntimeSettings()
    context_config = context_settings or ContextSettings()
    app_config = phase1_settings or Phase1Settings()
    inventory = InventoryService(
        YamlInventoryRepository(app_config.inventory_path).load()
    )
    evidence = FileEvidencePort(app_config.evidence_root)
    audit = JsonlAuditPort(app_config.audit_path)
    remote = AsyncSSHRemoteAccess(
        inventory,
        max_concurrent_hosts=runtime_config.max_concurrent_hosts,
    )
    policy = Phase1ReadOnlyPolicy(inventory.environment_id)
    runtime = build_runtime(
        llm,
        runtime_config,
        linux_registrations(remote, inventory),
        policy,
        InventoryTargetResolver(inventory),
        audit,
        evidence,
        SecretRedactor(redaction_secrets),
    )
    assembler = FleetOpsContextAssembler(inventory, evidence, context_config)
    agent = FleetOpsAgent.create_phase1(
        runtime.runtime,
        inventory,
        assembler,
        DiagnosisAuditService(audit),
    )
    event_sink: EventSink = (
        BestEffortEventSink(JsonlEventSink(app_config.trace_path))
        if app_config.trace_enabled
        else DiscardEventSink()
    )
    return Phase1Bundle(
        runtime=runtime,
        agent=agent,
        inventory=inventory,
        remote=remote,
        evidence=evidence,
        audit=audit,
        event_sink=event_sink,
    )


def new_phase1_run_context(
    bundle: Phase1Bundle,
    *,
    actor_id: str,
    spec: RunSpec,
    run_id: str | None = None,
) -> RunContext:
    return new_run_context(
        bundle.runtime,
        actor_id,
        spec,
        bundle.event_sink,
        run_id=run_id,
    )
