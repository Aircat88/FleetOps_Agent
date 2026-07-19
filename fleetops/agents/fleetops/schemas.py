"""Phase 0 request, model-output, and report boundaries."""

from pydantic import BaseModel, ConfigDict, Field, field_validator


class FleetOpsRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    query: str = Field(min_length=1)
    environment_id: str = Field(min_length=1)

    @field_validator("query", "environment_id")
    @classmethod
    def reject_whitespace(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("value must not be blank")
        return value


class DiagnosisHypothesis(BaseModel):
    model_config = ConfigDict(frozen=True)

    cause: str = Field(min_length=1)
    confidence: float = Field(ge=0.0, le=1.0)
    supporting_evidence_refs: tuple[str, ...] = ()
    opposing_evidence_refs: tuple[str, ...] = ()


class CollectionGap(BaseModel):
    model_config = ConfigDict(frozen=True)

    target_id: str | None = None
    code: str = Field(min_length=1)
    safe_message: str = Field(min_length=1)


class DiagnosisModelOutput(BaseModel):
    """Strict JSON object expected from DiagnoseNode's one LLM call."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    hypotheses: tuple[DiagnosisHypothesis, ...]
    unknowns: tuple[str, ...]
    recommendations: tuple[str, ...]


class DiagnosisReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    query: str
    environment_id: str
    target_ids: tuple[str, ...]
    hypotheses: tuple[DiagnosisHypothesis, ...]
    evidence_refs: tuple[str, ...]
    unknowns: tuple[str, ...]
    recommendations: tuple[str, ...]

