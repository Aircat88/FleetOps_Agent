"""Generic ContextContributor for deterministic hints and later selector results."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from fleetops.application.ports.memory import MemoryHintPort
from fleetops.domain.project import ProjectAccessContext
from fleetops.plugins.contracts import ContextAttachment, ContextContributionRequest
from fleetops.plugins.memory.selector import SemanticMemorySelector


class MemoryContextContributor:
    contributor_id = "memory_hint"
    max_attachments = 5
    max_bytes = 2_048

    def __init__(
        self, hints: MemoryHintPort, *, selector: SemanticMemorySelector | None = None,
        recall_mode: str = "hybrid",
        enabled: Callable[[ProjectAccessContext], Awaitable[bool]] | None = None,
        max_attachments: int = 3,
        max_bytes: int = 1_536,
    ) -> None:
        if not 1 <= max_attachments <= 8 or not 1 <= max_bytes <= 4_096:
            raise ValueError("memory hint contributor limits are invalid")
        self._hints = hints
        self._selector = selector
        self._recall_mode = recall_mode
        self._enabled = enabled
        self.max_attachments = max_attachments
        self.max_bytes = max_bytes
        self._selector_tasks: dict[str, asyncio.Task[tuple[ContextAttachment, ...]]] = {}

    async def contribute(self, request: ContextContributionRequest) -> tuple[ContextAttachment, ...]:
        if not isinstance(request.access, ProjectAccessContext):
            return ()
        if self._enabled is not None and not await self._enabled(request.access):
            return ()
        if request.iteration > 0:
            task = self._selector_tasks.get(request.request_id)
            if task is None or not task.done():
                return ()
            self._selector_tasks.pop(request.request_id, None)
            try:
                return task.result()
            except Exception:
                return ()
        hits = await self._hints.hints(
            request.access, request.user_text, limit=self.max_attachments, max_bytes=self.max_bytes
        )
        if self._recall_mode == "hybrid" and self._selector is not None:
            self._selector_tasks[request.request_id] = asyncio.create_task(
                self._select(request.access, request.user_text),
                name=f"fleetops-memory-selector-{request.request_id}",
            )
        return tuple(ContextAttachment(
            contributor_id=self.contributor_id,
            attachment_id=item.revision_id,
            kind="historical_memory_hint",
            text=(
                "Historical memory hint (not current fact): " + item.title + " - " + item.summary
                + (f"; age_days={item.age_days}" if item.age_days else "")
            ),
            citations=(item.citation,) if item.citation else (),
        ) for item in hits)

    async def discard(self, request_id: str) -> None:
        task = self._selector_tasks.pop(request_id, None)
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _select(
        self, access: ProjectAccessContext, user_text: str
    ) -> tuple[ContextAttachment, ...]:
        assert self._selector is not None
        selected = await self._selector.select(access, user_text)
        used = 0
        attachments: list[ContextAttachment] = []
        for item in selected[:self.max_attachments]:
            text = (
                "Historical memory selected for possible relevance (not current fact): "
                + item.title + "\n" + item.content
                + ("\nConditions: " + item.applicable_conditions
                   if item.applicable_conditions else "")
            )
            available = self.max_bytes - used
            if available <= 0:
                break
            encoded = text.encode("utf-8")[:available]
            text = encoded.decode("utf-8", errors="ignore").strip()
            if not text:
                break
            used += len(text.encode("utf-8"))
            attachments.append(ContextAttachment(
                contributor_id=self.contributor_id,
                attachment_id="semantic-" + item.revision_id,
                kind="historical_memory_selected",
                text=text,
                citations=(item.citation,) if item.citation else (),
            ))
        return tuple(attachments)
