"""Bounded, turn-local hybrid Memory selector."""

from __future__ import annotations

import asyncio
import json
from typing import Protocol

from fleetops.application.services.memory_service import MemoryService
from fleetops.domain.memory import MemorySearchResult
from fleetops.domain.project import ProjectAccessContext
from fleetops.llm.client import LLMClient
from fleetops.llm.events import LLMStreamEventType
from fleetops.llm.types import LLMMessage, LLMRequest, LLMRole
from fleetops.plugins.memory.instructions import SELECTOR_PROMPT


class SemanticMemorySelector(Protocol):
    async def select(
        self, access: ProjectAccessContext, user_text: str
    ) -> tuple[MemorySearchResult, ...]: ...


class ModelMemorySelector:
    """Select from a pre-authorized FTS manifest; the model never sees scope IDs."""

    def __init__(
        self, service: MemoryService, llm: LLMClient, *, timeout_seconds: float = 1.5
    ) -> None:
        self._service = service
        self._llm = llm
        self._timeout_seconds = timeout_seconds

    async def select(
        self, access: ProjectAccessContext, user_text: str
    ) -> tuple[MemorySearchResult, ...]:
        settings = self._service.settings
        candidates = await self._service.search(
            access, user_text, limit=settings.semantic_manifest_max_items,
        )
        if not candidates:
            return ()
        manifest: list[dict[str, str]] = []
        used = 0
        for item in candidates:
            entry = {
                "revision_id": item.revision_id,
                "title": item.title,
                "content": item.content,
                "conditions": item.applicable_conditions,
                "scope": item.scope.value,
            }
            encoded = json.dumps(entry, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            if len(encoded) > settings.semantic_item_max_bytes:
                entry["content"] = entry["content"].encode("utf-8")[:settings.semantic_item_max_bytes // 2].decode("utf-8", errors="ignore")
                entry["conditions"] = entry["conditions"].encode("utf-8")[:settings.semantic_item_max_bytes // 4].decode("utf-8", errors="ignore")
                encoded = json.dumps(entry, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            if manifest and used + len(encoded) > settings.semantic_input_max_bytes:
                break
            manifest.append(entry)
            used += len(encoded)
        request = LLMRequest(
            messages=(
                LLMMessage(role=LLMRole.SYSTEM, content=SELECTOR_PROMPT.text),
                LLMMessage(
                    role=LLMRole.USER,
                    content=(
                        "<user-request>\n" + user_text.encode("utf-8")[:settings.semantic_input_max_bytes // 2].decode("utf-8", errors="ignore")
                        + "\n</user-request>\n<authorized-manifest>\n"
                        + json.dumps(manifest, ensure_ascii=False, separators=(",", ":"))
                        + "\n</authorized-manifest>"
                    ),
                ),
            ),
            tools=(), tool_choice="none", temperature=0.0,
            max_output_tokens=min(SELECTOR_PROMPT.token_budget, settings.semantic_output_tokens),
        )
        try:
            async with asyncio.timeout(settings.semantic_timeout_ms / 1000):
                parts: list[str] = []
                async for event in self._llm.stream(request):
                    if event.type is LLMStreamEventType.TEXT_DELTA and event.text:
                        parts.append(event.text)
                        if sum(len(item.encode("utf-8")) for item in parts) > settings.semantic_output_tokens * 8:
                            return ()
        except (asyncio.TimeoutError, Exception):
            return ()
        try:
            selected = json.loads("".join(parts))
        except json.JSONDecodeError:
            return ()
        if not isinstance(selected, list):
            return ()
        accepted = {
            item for item in selected[:settings.semantic_max_items]
            if isinstance(item, str) and len(item) <= 128
        }
        return tuple(item for item in candidates if item.revision_id in accepted)
