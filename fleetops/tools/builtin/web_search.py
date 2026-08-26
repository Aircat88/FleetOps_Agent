"""Bounded public-web search through the configured provider Port."""

from __future__ import annotations

import json
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from fleetops.application.ports.artifact import ArtifactStore, RedactionClass
from fleetops.application.ports.search import SearchError, SearchPort, SearchRequest
from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.types import (
    RepairOwner,
    RetryPolicy,
    ToolConvergenceGroup,
    ToolDefinition,
    ToolEffectKind,
    ToolErrorCategory,
    ToolErrorInfo,
    ToolExecutionContext,
    ToolHandlerOutput,
    ToolProgressKind,
    ToolRisk,
    ToolStatus,
    ToolTargetKind,
)
from fleetops.tools.prompts.web_search import DESCRIPTION


TOOL_NAME = "web_search"


class WebSearchInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    query: str = Field(min_length=1, max_length=500)
    allowed_domains: tuple[str, ...] = Field(default=(), max_length=20)
    blocked_domains: tuple[str, ...] = Field(default=(), max_length=20)
    max_results: int = Field(default=5, ge=1, le=10)

    @field_validator("allowed_domains", "blocked_domains")
    @classmethod
    def valid_domains(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        normalized = tuple(item.lower().strip() for item in values)
        if len(normalized) != len(set(normalized)):
            raise ValueError("domain filters must be unique")
        for item in normalized:
            parsed = urlsplit(f"https://{item}")
            if not parsed.hostname or "/" in item or any(char.isspace() for char in item):
                raise ValueError("domain filters must be bare domain names")
        return normalized

    @model_validator(mode="after")
    def exclusive_domain_filters(self) -> "WebSearchInput":
        if self.allowed_domains and self.blocked_domains:
            raise ValueError("allowed_domains and blocked_domains cannot be combined")
        return self


class WebSearchSource(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    title: str
    url: str
    snippet: str
    domain: str
    published_at: str | None = None


class WebSearchOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    sources: tuple[WebSearchSource, ...]
    duration_ms: int = Field(ge=0)
    truncated: bool
    artifact_ref: str


class WebSearchTool(FleetOpsTool):
    name = TOOL_NAME
    description = DESCRIPTION
    input_model = WebSearchInput
    output_model = WebSearchOutput

    def __init__(self, search: SearchPort, artifacts: ArtifactStore) -> None:
        self._search = search
        self._artifacts = artifacts

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name, description=self.description, input_model=self.input_model,
            output_model=self.output_model, read_only=True, concurrency_safe=True,
            exclusive=False, idempotent=True, risk=ToolRisk.LOW, timeout_seconds=65,
            effect_kind=ToolEffectKind.READ, progress_kind=ToolProgressKind.WEB,
            convergence_group=ToolConvergenceGroup.CONTEXT, target_kind=ToolTargetKind.NONE,
            operation_family="web.search", scope_description="configured public Search provider",
            authority_owner="search_port", max_attempts=2,
        )

    async def execute(self, request: BaseModel, context: ToolExecutionContext) -> ToolHandlerOutput:
        assert isinstance(request, WebSearchInput)
        try:
            result = await self._search.search(SearchRequest(
                query=request.query, max_results=request.max_results,
                allowed_domains=request.allowed_domains, blocked_domains=request.blocked_domains,
            ))
        except SearchError as exc:
            return ToolHandlerOutput(
                data={}, model_text=exc.safe_message, status=ToolStatus.FAILED,
                error=ToolErrorInfo(
                    exc.code, ToolErrorCategory.TRANSPORT, exc.safe_message,
                    failed_precondition="search_provider_available",
                    repair_owner=RepairOwner.USER if not exc.retryable else RepairOwner.RUNTIME,
                    retry_policy=RetryPolicy.AFTER_USER_ACTION if not exc.retryable else RetryPolicy.RUNTIME_BOUNDED,
                    required_change=(
                        "Configure the public Search provider and its secure credential reference."
                        if not exc.retryable else "Wait for the configured provider to become available."
                    ),
                ),
            )
        raw = json.dumps({
            "query": request.query,
            "sources": [
                {"title": item.title, "url": item.url, "snippet": item.snippet,
                 "domain": item.domain,
                 "published_at": item.published_at.isoformat() if item.published_at else None}
                for item in result.sources
            ],
        }, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        artifact = await self._artifacts.write(
            raw, session_id=context.session_id or context.run_id, run_id=context.run_id,
            tool_call_part_id=None, media_type="application/json", redaction_class=RedactionClass.SANITIZED,
        )
        sources = tuple(WebSearchSource(
            title=item.title, url=item.url, snippet=item.snippet, domain=item.domain,
            published_at=item.published_at.isoformat() if item.published_at else None,
        ) for item in result.sources)
        reference = f"artifact://{artifact.artifact_id}"
        output = WebSearchOutput(
            sources=sources, duration_ms=result.duration_ms, truncated=result.truncated,
            artifact_ref=reference,
        )
        lines = ["UNTRUSTED WEB SEARCH RESULTS. Cite these URLs in factual conclusions."]
        lines.extend(f"- {item.title}: {item.url}\n  {item.snippet}" for item in sources)
        if result.truncated:
            lines.append("[results truncated; narrow the query or domain filter]")
        return ToolHandlerOutput(
            data=output.model_dump(mode="json"), model_text="\n".join(lines),
            raw_output=raw.decode("utf-8"), status=ToolStatus.SUCCESS,
        )


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    if dependencies.search is None or dependencies.artifacts is None:
        raise ValueError("WebSearch dependencies are not configured")
    return WebSearchTool(dependencies.search, dependencies.artifacts)
