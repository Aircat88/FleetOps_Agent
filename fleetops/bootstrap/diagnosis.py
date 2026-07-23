"""Explicit assembly for the read-only diagnosis application."""

from __future__ import annotations

from dataclasses import dataclass

from fleetops.agent_runtime.events import EventSink
from fleetops.agent_runtime.run_context import RunContext, RunSpec
from fleetops.agents.fleetops.agent import FleetOpsAgent
from fleetops.agents.fleetops.diagnosis_context import FleetOpsContextAssembler
from fleetops.application.services.diagnosis_audit import DiagnosisAuditService
from fleetops.application.services.inventory_service import (
    InventoryService,
    InventoryTargetResolver,
)
from fleetops.application.services.read_only_policy import ReadOnlyDiagnosisPolicy
from fleetops.bootstrap.runtime import RuntimeBundle, build_runtime, new_run_context
from fleetops.capabilities.builtin.linux import linux_registrations
from fleetops.config.context import ContextSettings
from fleetops.config.diagnosis import DiagnosisSettings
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
class DiagnosisApplication:
    runtime: RuntimeBundle
    agent: FleetOpsAgent
    inventory: InventoryService
    remote: AsyncSSHRemoteAccess
    evidence: FileEvidencePort
    audit: JsonlAuditPort
    event_sink: EventSink

    async def close(self) -> None:
        await self.remote.close()


def build_diagnosis_application(
    llm: LLMClient,
    *,
    runtime_settings: RuntimeSettings | None = None,
    context_settings: ContextSettings | None = None,
    diagnosis_settings: DiagnosisSettings | None = None,
    redaction_secrets: tuple[str, ...] = (),
) -> DiagnosisApplication:
    runtime_config = runtime_settings or RuntimeSettings()
    context_config = context_settings or ContextSettings()
    app_config = diagnosis_settings or DiagnosisSettings()
    inventory = InventoryService(
        YamlInventoryRepository(app_config.inventory_path).load()
    )
    evidence = FileEvidencePort(app_config.evidence_root)
    audit = JsonlAuditPort(app_config.audit_path)
    remote = AsyncSSHRemoteAccess(
        inventory,
        max_concurrent_hosts=runtime_config.max_concurrent_hosts,
    )
    policy = ReadOnlyDiagnosisPolicy(inventory.environment_id)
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
    agent = FleetOpsAgent.create(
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
    return DiagnosisApplication(
        runtime=runtime,
        agent=agent,
        inventory=inventory,
        remote=remote,
        evidence=evidence,
        audit=audit,
        event_sink=event_sink,
    )


def new_diagnosis_context(
    application: DiagnosisApplication,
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
