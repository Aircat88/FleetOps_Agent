"""FleetOps-specific Inventory and Canonical Evidence context assembly."""

from __future__ import annotations

import json

from fleetops.agents.fleetops.prompts import PHASE1_DIAGNOSIS_SYSTEM_PROMPT
from fleetops.agents.fleetops.state import FleetOpsAgentState
from fleetops.application.ports.evidence import EvidenceReader, EvidenceRef
from fleetops.application.services.inventory_service import InventoryService
from fleetops.config.context import ContextSettings
from fleetops.context.selector import ContextSelector
from fleetops.context.token_counter import HeuristicTokenEstimator
from fleetops.context.truncator import ContextTruncator, TruncationDirection
from fleetops.context.types import (
    ContextKind,
    ContextPacket,
    ContextSelectionResult,
    Sensitivity,
    TrustLevel,
)


class FleetOpsContextAssembler:
    def __init__(
        self,
        inventory: InventoryService,
        evidence: EvidenceReader,
        settings: ContextSettings,
    ) -> None:
        self._inventory = inventory
        self._evidence = evidence
        self._settings = settings
        self._estimator = HeuristicTokenEstimator()
        self._selector = ContextSelector(
            self._estimator,
            max_packet_bytes=settings.max_packet_bytes,
            max_packet_chars=settings.max_packet_chars,
        )
        self._truncator = ContextTruncator(self._estimator)

    async def assemble(self, state: FleetOpsAgentState) -> ContextSelectionResult:
        packets = [
            self._packet(
                "instructions",
                ContextKind.INSTRUCTION,
                PHASE1_DIAGNOSIS_SYSTEM_PROMPT,
                priority=0,
                required=True,
                trust=TrustLevel.TRUSTED,
                source_id="fleetops:phase1-prompt",
            ),
            self._packet(
                "task",
                ContextKind.TASK,
                json.dumps(
                    {
                        "query": state.query,
                        "environment_id": state.environment_id,
                        "target_ids": state.target_ids,
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                priority=1,
                required=True,
                trust=TrustLevel.TRUSTED,
                source_id="fleetops:request",
            ),
            self._packet(
                "inventory",
                ContextKind.INVENTORY,
                self._inventory_projection(state),
                priority=2,
                required=True,
                trust=TrustLevel.TRUSTED,
                source_id="inventory",
                source_version=str(self._inventory.inventory.schema_version),
            ),
        ]
        for index, reference in enumerate(state.evidence_refs):
            envelope = await self._evidence.load(EvidenceRef(reference))
            content = json.dumps(envelope, ensure_ascii=False, sort_keys=True)
            preview = self._truncator.truncate(
                content,
                evidence_ref=reference,
                max_tokens=self._settings.max_evidence_tokens,
                max_bytes=self._settings.max_packet_bytes,
                max_chars=self._settings.max_packet_chars,
                direction=TruncationDirection.TAIL,
            )
            packets.append(
                self._packet(
                    f"evidence-{index + 1}",
                    ContextKind.EVIDENCE,
                    preview.content,
                    priority=10 + index,
                    required=True,
                    trust=TrustLevel.UNTRUSTED,
                    source_id=str(envelope["tool_name"]),
                    evidence_ref=reference,
                    entity_ids=tuple(envelope["target_ids"]),
                )
            )
        return self._selector.select(
            tuple(packets),
            max_tokens=self._settings.max_tokens,
            allow_restricted=False,
        )

    def _inventory_projection(self, state: FleetOpsAgentState) -> str:
        host_ids = set(state.target_ids)
        services = []
        for service in self._inventory.inventory.services:
            instance_ids = {item.host_id for item in service.instances}
            if instance_ids & host_ids:
                services.append(
                    {
                        "id": service.id,
                        "instances": [item.model_dump() for item in service.instances],
                        "depends_on": service.depends_on,
                    }
                )
        hosts = [
            host.model_dump(exclude={"address", "network_address"})
            for host in self._inventory.inventory.hosts
            if host.id in host_ids
        ]
        return json.dumps(
            {"environment": state.environment_id, "hosts": hosts, "services": services},
            ensure_ascii=False,
            sort_keys=True,
        )

    def _packet(
        self,
        packet_id: str,
        kind: ContextKind,
        content: str,
        *,
        priority: int,
        required: bool,
        trust: TrustLevel,
        source_id: str,
        source_version: str | None = None,
        evidence_ref: str | None = None,
        entity_ids: tuple[str, ...] = (),
    ) -> ContextPacket:
        return ContextPacket(
            packet_id=packet_id,
            kind=kind,
            content=content,
            priority=priority,
            required=required,
            trust=trust,
            sensitivity=Sensitivity.INTERNAL,
            source_id=source_id,
            source_version=source_version,
            occurred_at=None,
            entity_ids=entity_ids,
            evidence_ref=evidence_ref,
            estimated_tokens=self._estimator.count_text(content),
            truncatable=False,
        )
