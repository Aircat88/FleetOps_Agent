"""Restricted background extractor that can create pending candidates only."""

from __future__ import annotations

import asyncio
import re

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from fleetops.application.ports.memory import MemoryReviewSourcePort
from fleetops.application.services.memory_review_scheduler import ReviewJob, ReviewWorkerResult
from fleetops.application.services.memory_service import MemoryService, MemoryServiceError
from fleetops.domain.memory import MemoryKind, MemoryScope
from fleetops.domain.project import ProjectAccessContext
from fleetops.llm.client import LLMClient
from fleetops.llm.events import LLMStreamEventType
from fleetops.llm.types import LLMMessage, LLMRequest, LLMRole
from fleetops.plugins.memory.instructions import REVIEW_POLICY_PROMPT


_SENSITIVE = re.compile(r"(?:api[_ -]?key|token|password|secret|private key)", re.IGNORECASE)


class MemoryReviewCandidate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    title: str = Field(min_length=1, max_length=256)
    content: str = Field(min_length=1, max_length=16 * 1024)
    kind: MemoryKind = MemoryKind.PROJECT_CONTEXT
    scope: MemoryScope = MemoryScope.PROJECT
    applicable_conditions: str = Field(default="", max_length=2048)
    reason: str = Field(min_length=1, max_length=1024)
    source_ids: tuple[str, ...] = Field(min_length=1, max_length=16)


class MemoryReviewResultPayload(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    candidates: tuple[MemoryReviewCandidate, ...] = Field(default=(), max_length=8)


class SessionMemoryReviewWorker:
    """Reads only a bounded Session message projection and creates no confirmed fact."""

    def __init__(
        self, source: MemoryReviewSourcePort, service: MemoryService, llm: LLMClient,
        *, input_tokens: int = 4_000, output_tokens: int = 1_200,
        timeout_seconds: float = 8.0,
    ) -> None:
        self._source = source
        self._service = service
        self._llm = llm
        self._input_tokens = input_tokens
        self._output_tokens = output_tokens
        self._timeout_seconds = timeout_seconds

    async def review(self, job: ReviewJob) -> ReviewWorkerResult:
        input_tokens = job.review_input_tokens or self._input_tokens
        output_tokens_limit = job.review_output_tokens or self._output_tokens
        timeout_seconds = job.review_timeout_seconds or self._timeout_seconds
        window = await self._source.read_window(
            session_id=job.session_id, after_cursor=job.source_cursor,
            window_end=job.window_end, max_bytes=input_tokens * 4,
        )
        if not window.material:
            return ReviewWorkerResult(True, next_cursor=window.end_cursor or job.source_cursor)
        candidates, output_tokens = await self._extract(
            window.material, output_tokens=output_tokens_limit,
            timeout_seconds=timeout_seconds,
        )
        if candidates is None:
            return ReviewWorkerResult(False, error_code="review_extract_failed")
        access = ProjectAccessContext(
            job.actor_id, job.project_id, job.session_id, job.environment_id,
            job.workspace_root, job.scope_revision,
        )
        try:
            sources = await self._source.resolve_sources(
                access, tuple(item.citation for item in window.sources),
            )
        except Exception:
            return ReviewWorkerResult(False, error_code="review_source_denied")
        result_count = 0
        by_citation = {source.citation: source for source in sources}
        for item in candidates:
            try:
                title, content = item.title.strip(), item.content.strip()
                if not title or not content or _SENSITIVE.search(title + "\n" + content):
                    continue
                candidate_sources = tuple(
                    by_citation[source_id] for source_id in item.source_ids
                    if source_id in by_citation
                )
                if len(candidate_sources) != len(item.source_ids) or not candidate_sources:
                    continue
                await self._service.propose_from_review_window(
                    access, kind=item.kind,
                    title=title[:256], content=content[:16 * 1024],
                    applicable_conditions=item.applicable_conditions[:2048],
                    sources=candidate_sources, suggested_scope=item.scope,
                    reason=item.reason[:1024],
                )
                result_count += 1
            except (KeyError, TypeError, ValueError, MemoryServiceError):
                continue
        return ReviewWorkerResult(
            True, next_cursor=window.end_cursor or job.source_cursor,
            result_count=result_count,
            input_tokens=len(window.material.encode("utf-8")) // 4,
            output_tokens=output_tokens,
        )

    async def _extract(
        self, material: str, *, output_tokens: int, timeout_seconds: float,
    ) -> tuple[tuple[MemoryReviewCandidate, ...] | None, int]:
        request = LLMRequest(
            messages=(
                LLMMessage(role=LLMRole.SYSTEM, content=REVIEW_POLICY_PROMPT.text),
                LLMMessage(role=LLMRole.USER, content=(
                    "Return JSON matching {\"candidates\":[{title,content,kind,scope,applicable_conditions,reason,source_ids}]}. "
                    "Return {\"candidates\":[]} when no candidate is appropriate.\n"
                    "<review-window>\n" + material + "\n</review-window>"
                )),
            ), tools=(), tool_choice="none", temperature=0.0,
            max_output_tokens=min(REVIEW_POLICY_PROMPT.token_budget, output_tokens),
        )
        try:
            async with asyncio.timeout(timeout_seconds):
                parts: list[str] = []
                async for event in self._llm.stream(request):
                    if event.type is LLMStreamEventType.TEXT_DELTA and event.text:
                        parts.append(event.text)
                        if sum(len(value) for value in parts) > 12_000:
                            return None, 0
            output = "".join(parts)
            value = MemoryReviewResultPayload.model_validate_json(output)
            return value.candidates, len(output.encode("utf-8")) // 4
        except (asyncio.TimeoutError, ValidationError, ValueError):
            return None, 0
        except Exception:
            return None, 0
