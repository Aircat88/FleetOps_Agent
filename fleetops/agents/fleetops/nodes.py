"""Independently testable nodes for the offline fake diagnosis."""

from __future__ import annotations

import json
import re

from pydantic import ValidationError

from fleetops.agent_runtime.tools.types import ToolCallIntent, ToolStatus
from fleetops.agent_runtime.workflow.node import NodeContext
from fleetops.agent_runtime.workflow.types import NodeResult
from fleetops.agents.fleetops.prompts import FAKE_DIAGNOSIS_SYSTEM_PROMPT
from fleetops.agents.fleetops.schemas import (
    CollectionGap,
    DiagnosisModelOutput,
    DiagnosisReport,
)
from fleetops.agents.fleetops.state import FleetOpsAgentState
from fleetops.llm.types import LLMMessage, LLMRequest, LLMRole

_TARGET_PATTERN = re.compile(r"\b(?:app|gateway|data)-\d+\b", re.IGNORECASE)
_SERVICE_PATTERN = re.compile(r"\b[a-z][a-z0-9-]*-service\b", re.IGNORECASE)


class ScopeNode:
    async def run(
        self, state: FleetOpsAgentState, context: NodeContext
    ) -> NodeResult[FleetOpsAgentState]:
        del context
        target_ids = tuple(
            dict.fromkeys(item.lower() for item in _TARGET_PATTERN.findall(state.query))
        )
        services = tuple(
            dict.fromkeys(item.lower() for item in _SERVICE_PATTERN.findall(state.query))
        )
        if not target_ids:
            return NodeResult(state=state, route="invalid_scope")
        return NodeResult(
            state=state.model_copy(
                update={
                    "target_ids": target_ids,
                    "candidate_services": services,
                }
            ),
            route="scoped",
            metadata={"target_count": len(target_ids)},
        )


class CollectNode:
    async def run(
        self, state: FleetOpsAgentState, context: NodeContext
    ) -> NodeResult[FleetOpsAgentState]:
        target_id = state.target_ids[0]
        service_name = (
            state.candidate_services[0]
            if state.candidate_services
            else "unknown-service"
        )
        intent = ToolCallIntent(
            call_id=f"collect-{context.run.run_id}",
            tool_name="linux.service_status",
            arguments_json=json.dumps(
                {"target_id": target_id, "service_name": service_name},
                sort_keys=True,
                separators=(",", ":"),
            ),
            requested_by_model=False,
        )
        result = await context.tools.invoke(intent, context.run)
        if result.status in (ToolStatus.SUCCESS, ToolStatus.PARTIAL):
            observation = {
                "tool": intent.tool_name,
                "target_ids": list(state.target_ids),
                "status": result.status.value,
                "data": dict(result.data),
                "evidence_refs": list(result.evidence_refs),
            }
            return NodeResult(
                state=state.model_copy(
                    update={
                        "evidence_refs": tuple(
                            dict.fromkeys(state.evidence_refs + result.evidence_refs)
                        ),
                        "observations": state.observations + (observation,),
                    }
                ),
                route="collected",
                metadata={"evidence_count": len(result.evidence_refs)},
            )

        error = result.error
        gap = CollectionGap(
            target_id=target_id,
            code=error.code if error else "collection_failed",
            safe_message=(
                error.safe_message if error else "Evidence collection failed"
            ),
        )
        return NodeResult(
            state=state.model_copy(
                update={"collection_gaps": state.collection_gaps + (gap,)}
            ),
            route="collection_failed",
        )


class DiagnoseNode:
    async def run(
        self, state: FleetOpsAgentState, context: NodeContext
    ) -> NodeResult[FleetOpsAgentState]:
        if not state.evidence_refs:
            return NodeResult(state=state, route="insufficient_evidence")

        projection = json.dumps(
            {
                "query": state.query,
                "environment_id": state.environment_id,
                "target_ids": state.target_ids,
                "evidence_refs": state.evidence_refs,
                "observations": state.observations,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        response = await context.call_llm(
            LLMRequest(
                messages=(
                    LLMMessage(
                        role=LLMRole.SYSTEM,
                        content=FAKE_DIAGNOSIS_SYSTEM_PROMPT,
                    ),
                    LLMMessage(role=LLMRole.USER, content=projection),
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
                cited_refs = set(hypothesis.supporting_evidence_refs) | set(
                    hypothesis.opposing_evidence_refs
                )
                if not hypothesis.supporting_evidence_refs or not cited_refs <= allowed_refs:
                    raise ValueError("diagnosis cites missing or insufficient evidence")
        except (json.JSONDecodeError, ValidationError, ValueError, TypeError):
            return NodeResult(
                state=state.model_copy(
                    update={"diagnosis_error_code": "invalid_model_output"}
                ),
                route="invalid_model_output",
            )

        return NodeResult(
            state=state.model_copy(
                update={
                    "hypotheses": diagnosis.hypotheses,
                    "unknowns": diagnosis.unknowns,
                    "recommendations": diagnosis.recommendations,
                }
            ),
            route="diagnosed",
            metadata={"hypothesis_count": len(diagnosis.hypotheses)},
        )


class ReportNode:
    async def run(
        self, state: FleetOpsAgentState, context: NodeContext
    ) -> NodeResult[FleetOpsAgentState]:
        del context
        unknowns = list(state.unknowns)
        recommendations = list(state.recommendations)
        if not state.target_ids:
            unknowns.append("No valid diagnosis target was found in the request.")
        if state.collection_gaps:
            unknowns.extend(gap.safe_message for gap in state.collection_gaps)
        if state.diagnosis_error_code == "invalid_model_output":
            unknowns.append("The model returned an invalid diagnosis object.")
        if not state.evidence_refs and state.target_ids:
            unknowns.append("No canonical evidence was available for diagnosis.")
        if not recommendations and not state.hypotheses:
            recommendations.append("Collect additional evidence before remediation.")
        report = DiagnosisReport(
            query=state.query,
            environment_id=state.environment_id,
            target_ids=state.target_ids,
            hypotheses=state.hypotheses,
            evidence_refs=state.evidence_refs,
            unknowns=tuple(dict.fromkeys(unknowns)),
            recommendations=tuple(dict.fromkeys(recommendations)),
            health_assessments=state.health_assessments,
        )
        return NodeResult(
            state=state.model_copy(update={"report": report}),
            route="done",
        )
