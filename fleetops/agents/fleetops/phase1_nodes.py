"""Phase 1 real read-only diagnosis nodes."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re

from pydantic import ValidationError

from fleetops.agent_runtime.events import RuntimeEventType
from fleetops.agent_runtime.tools.types import ToolCallIntent, ToolStatus
from fleetops.agent_runtime.workflow.node import NodeContext
from fleetops.agent_runtime.workflow.types import NodeResult
from fleetops.agents.fleetops.nodes import ReportNode
from fleetops.agents.fleetops.phase1_context import FleetOpsContextAssembler
from fleetops.agents.fleetops.prompts import PHASE1_DIAGNOSIS_SYSTEM_PROMPT
from fleetops.agents.fleetops.schemas import (
    CollectionGap,
    DiagnosisModelOutput,
    HostHealthAssessment,
    InvestigationRequest,
)
from fleetops.agents.fleetops.state import FleetOpsAgentState
from fleetops.application.services.inventory_service import InventoryService
from fleetops.llm.types import LLMMessage, LLMRequest, LLMRole


_HOST_CANDIDATE = re.compile(r"\b[a-z][a-z0-9-]*-\d+\b", re.IGNORECASE)


class Phase1ScopeNode:
    def __init__(self, inventory: InventoryService) -> None:
        self._inventory = inventory

    async def run(
        self, state: FleetOpsAgentState, context: NodeContext
    ) -> NodeResult[FleetOpsAgentState]:
        del context
        query = state.query.lower()
        candidate_hosts = tuple(
            dict.fromkeys(item.lower() for item in _HOST_CANDIDATE.findall(query))
        )
        service_ids = tuple(
            service.id
            for service in self._inventory.inventory.services
            if service.id.lower() in query
        )
        known_hosts = {host.id for host in self._inventory.inventory.hosts}
        if candidate_hosts and not set(candidate_hosts) <= known_hosts:
            return NodeResult(state=state, route="invalid_scope")
        try:
            if candidate_hosts and service_ids:
                allowed = set()
                for service_id in service_ids:
                    allowed.update(self._inventory.host_ids_for_service(service_id))
                if not set(candidate_hosts) <= allowed:
                    return NodeResult(state=state, route="invalid_scope")
                targets = candidate_hosts
            else:
                targets = self._inventory.resolve_scope(
                    environment_id=state.environment_id,
                    host_ids=candidate_hosts,
                    service_ids=service_ids,
                )
        except (KeyError, ValueError):
            return NodeResult(state=state, route="invalid_scope")
        if not targets:
            return NodeResult(state=state, route="invalid_scope")
        return NodeResult(
            state=state.model_copy(
                update={"target_ids": targets, "candidate_services": service_ids}
            ),
            route="scoped",
            metadata={"target_count": len(targets)},
        )


class Phase1CollectNode:
    def __init__(self, inventory: InventoryService) -> None:
        self._inventory = inventory

    async def run(
        self, state: FleetOpsAgentState, context: NodeContext
    ) -> NodeResult[FleetOpsAgentState]:
        investigations = (
            state.pending_investigations
            if state.pending_investigations
            else self._initial_plan(state)
            if state.collection_round == 0
            else ()
        )
        existing = set(state.executed_call_keys)
        planned = []
        for item in investigations:
            key = _call_key(item.tool_name, item.arguments)
            if key not in existing:
                planned.append((item, key))
                existing.add(key)
        if not planned:
            return NodeResult(
                state=state.model_copy(update={"pending_investigations": ()}),
                route="no_new_evidence",
            )

        async def invoke(index: int, item: InvestigationRequest):
            return item, await context.tools.invoke(
                ToolCallIntent(
                    call_id=f"collect-{context.run.run_id}-{state.collection_round}-{index}",
                    tool_name=item.tool_name,
                    arguments_json=json.dumps(
                        item.arguments,
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    ),
                    requested_by_model=state.collection_round > 0,
                ),
                context.run,
            )

        outcomes = await asyncio.gather(
            *(invoke(index, item) for index, (item, _) in enumerate(planned, 1))
        )
        evidence_refs = list(state.evidence_refs)
        observations = list(state.observations)
        gaps = list(state.collection_gaps)
        for item, result in outcomes:
            if result.status in (ToolStatus.SUCCESS, ToolStatus.PARTIAL):
                evidence_refs.extend(result.evidence_refs)
                observations.append(
                    {
                        "tool": item.tool_name,
                        "status": result.status.value,
                        "data": dict(result.data),
                        "target_results": [
                            {
                                "target_id": target.target_id,
                                "status": target.status.value,
                            }
                            for target in result.target_results
                        ],
                        "evidence_refs": list(result.evidence_refs),
                    }
                )
            if result.status not in (ToolStatus.SUCCESS,):
                error = result.error
                gaps.append(
                    CollectionGap(
                        code=error.code if error else "collection_partial",
                        safe_message=(
                            error.safe_message
                            if error
                            else "Evidence collection was incomplete"
                        ),
                    )
                )
        updated = state.model_copy(
            update={
                "evidence_refs": tuple(dict.fromkeys(evidence_refs)),
                "observations": tuple(observations),
                "collection_gaps": tuple(gaps),
                "collection_round": state.collection_round + 1,
                "pending_investigations": (),
                "executed_call_keys": state.executed_call_keys
                + tuple(key for _, key in planned),
                "health_assessments": _assess_health(
                    state.target_ids, tuple(observations)
                ),
            }
        )
        new_evidence_count = len(set(updated.evidence_refs) - set(state.evidence_refs))
        route = (
            "collected"
            if new_evidence_count > 0
            else "no_new_evidence"
            if state.evidence_refs
            else "collection_failed"
        )
        return NodeResult(
            state=updated,
            route=route,
            metadata={
                "evidence_count": len(updated.evidence_refs),
                "new_evidence_count": new_evidence_count,
                "collection_round": updated.collection_round,
            },
        )

    def _initial_plan(
        self, state: FleetOpsAgentState
    ) -> tuple[InvestigationRequest, ...]:
        plans: list[InvestigationRequest] = [
            InvestigationRequest(
                tool_name="linux.host_snapshot",
                arguments={"target_ids": list(state.target_ids)},
                reason="Collect host resource baselines",
            )
        ]
        for service_id in state.candidate_services:
            targets = tuple(
                host_id
                for host_id in state.target_ids
                if host_id in self._inventory.host_ids_for_service(service_id)
            )
            if not targets:
                continue
            base = {"target_ids": list(targets), "service_id": service_id}
            for tool_name, reason in (
                ("linux.service_status", "Check managed service processes"),
                ("linux.port_check", "Check managed service ports"),
                ("linux.recent_logs", "Collect recent service logs"),
                ("linux.config_summary", "Collect configuration fingerprints"),
            ):
                arguments = dict(base)
                if tool_name == "linux.recent_logs":
                    arguments["lines"] = 100
                plans.append(
                    InvestigationRequest(
                        tool_name=tool_name, arguments=arguments, reason=reason
                    )
                )
            if len(targets) >= 2:
                plans.append(
                    InvestigationRequest(
                        tool_name="linux.compare_config",
                        arguments=base,
                        reason="Compare configuration fingerprints across peers",
                    )
                )
            for dependency in self._inventory.dependency_service_ids(service_id):
                plans.append(
                    InvestigationRequest(
                        tool_name="linux.connectivity",
                        arguments={
                            "target_ids": list(targets),
                            "destination_service_id": dependency,
                        },
                        reason="Check registered dependency connectivity",
                    )
                )
        return tuple(plans)


class Phase1DiagnoseNode:
    def __init__(
        self,
        assembler: FleetOpsContextAssembler,
        *,
        max_investigation_rounds: int = 2,
    ) -> None:
        self._assembler = assembler
        self._max_rounds = max_investigation_rounds

    async def run(
        self, state: FleetOpsAgentState, context: NodeContext
    ) -> NodeResult[FleetOpsAgentState]:
        if not state.evidence_refs:
            return NodeResult(state=state, route="insufficient_evidence")
        selection = await self._assembler.assemble(state)
        for dropped in selection.dropped:
            await context.run.events.emit(
                RuntimeEventType.CONTEXT_PACKET_DROPPED,
                {"packet_id": dropped.packet_id, "reason_code": dropped.reason_code},
            )
        response = await context.call_llm(
            LLMRequest(
                messages=(
                    LLMMessage(
                        role=LLMRole.SYSTEM,
                        content=PHASE1_DIAGNOSIS_SYSTEM_PROMPT,
                    ),
                    LLMMessage(role=LLMRole.USER, content=selection.structured_text),
                ),
                temperature=0.0,
            )
        )
        try:
            raw = json.loads(response.text) if response.text is not None else None
            if not isinstance(raw, dict):
                raise ValueError("diagnosis output must be a JSON object")
            diagnosis = DiagnosisModelOutput.model_validate(raw)
            allowed_refs = set(state.evidence_refs)
            for hypothesis in diagnosis.hypotheses:
                cited = set(hypothesis.supporting_evidence_refs) | set(
                    hypothesis.opposing_evidence_refs
                )
                if not hypothesis.supporting_evidence_refs or not cited <= allowed_refs:
                    raise ValueError("diagnosis cites missing evidence")
        except (json.JSONDecodeError, ValidationError, ValueError, TypeError):
            return NodeResult(
                state=state.model_copy(
                    update={"diagnosis_error_code": "invalid_model_output"}
                ),
                route="invalid_model_output",
            )

        updates = {
            "hypotheses": diagnosis.hypotheses,
            "unknowns": diagnosis.unknowns,
            "recommendations": diagnosis.recommendations,
        }
        if diagnosis.needs_more_evidence and state.collection_round < self._max_rounds:
            existing = set(state.executed_call_keys)
            additional = tuple(
                item
                for item in diagnosis.additional_checks
                if _call_key(item.tool_name, item.arguments) not in existing
            )
            if additional:
                return NodeResult(
                    state=state.model_copy(
                        update={**updates, "pending_investigations": additional}
                    ),
                    route="needs_more_evidence",
                    metadata={"additional_check_count": len(additional)},
                )
        if diagnosis.needs_more_evidence:
            updates["unknowns"] = tuple(
                dict.fromkeys(
                    diagnosis.unknowns
                    + ("Additional investigation could not produce new evidence.",)
                )
            )
            return NodeResult(
                state=state.model_copy(update=updates), route="explicit_unknown"
            )
        return NodeResult(
            state=state.model_copy(update=updates),
            route="diagnosed",
            metadata={"hypothesis_count": len(diagnosis.hypotheses)},
        )


def _call_key(tool_name: str, arguments: dict) -> str:
    payload = json.dumps(
        {"tool": tool_name, "arguments": arguments},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _assess_health(
    target_ids: tuple[str, ...], observations: tuple[dict, ...]
) -> tuple[HostHealthAssessment, ...]:
    facts: dict[str, list[tuple[str, bool]]] = {target_id: [] for target_id in target_ids}
    for observation in observations:
        tool_name = observation.get("tool")
        if tool_name not in ("linux.service_status", "linux.port_check"):
            continue
        for item in observation.get("data", {}).get("results", []):
            host_id = item.get("host_id")
            if host_id not in facts:
                continue
            if tool_name == "linux.service_status":
                facts[host_id].append(("managed process is running", bool(item.get("running"))))
            else:
                facts[host_id].append(("managed port is listening", bool(item.get("listening"))))
    assessments = []
    for host_id in target_ids:
        host_facts = facts[host_id]
        if any(not value for _, value in host_facts):
            status = "unhealthy"
        elif len(host_facts) >= 2 and all(value for _, value in host_facts):
            status = "healthy"
        else:
            status = "unknown"
        reasons = tuple(
            label if value else label.replace(" is ", " is not ")
            for label, value in host_facts
        )
        assessments.append(
            HostHealthAssessment(host_id=host_id, status=status, reasons=reasons)
        )
    return tuple(assessments)


__all__ = (
    "Phase1ScopeNode",
    "Phase1CollectNode",
    "Phase1DiagnoseNode",
    "ReportNode",
)
