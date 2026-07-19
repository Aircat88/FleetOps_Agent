"""Immutable per-diagnosis product state."""

from typing import Any

from pydantic import BaseModel, ConfigDict

from fleetops.agents.fleetops.schemas import (
    CollectionGap,
    DiagnosisHypothesis,
    DiagnosisReport,
)


class FleetOpsAgentState(BaseModel):
    model_config = ConfigDict(frozen=True)

    query: str
    environment_id: str
    candidate_services: tuple[str, ...] = ()
    target_ids: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    observations: tuple[dict[str, Any], ...] = ()
    hypotheses: tuple[DiagnosisHypothesis, ...] = ()
    collection_gaps: tuple[CollectionGap, ...] = ()
    unknowns: tuple[str, ...] = ()
    recommendations: tuple[str, ...] = ()
    diagnosis_error_code: str | None = None
    report: DiagnosisReport | None = None

