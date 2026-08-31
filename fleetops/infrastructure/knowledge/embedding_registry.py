"""Knowledge embedding clients derived only from the model registry."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

from pydantic import SecretStr

from fleetops.infrastructure.knowledge.llama_index_adapter import LlamaIndexSemanticIndex
from fleetops.model_configuration.service import ModelConfigurationError, ModelConfigurationService


@dataclass(frozen=True, slots=True)
class _EmbeddingSettings:
    model: str
    base_url: str
    api_key: SecretStr
    timeout_seconds: float


class KnowledgeEmbeddingRegistry:
    """Build and query isolated generations with their declared embedding profile."""

    def __init__(
        self,
        repository,
        root: Path,
        configuration: ModelConfigurationService | None,
        *,
        batch_size: int,
        chunk_profile_id: str,
    ) -> None:
        self._repository = repository
        self._root = Path(root)
        self._configuration = configuration
        self._batch_size = batch_size
        self._chunk_profile_id = chunk_profile_id
        self._adapters: dict[tuple[str, int], LlamaIndexSemanticIndex] = {}
        self._lock = asyncio.Lock()

    async def active_profile_id(self) -> str | None:
        if self._configuration is None:
            return None
        state = await self._configuration.state()
        value = state.get("active_embedding_profile_id")
        return str(value) if value else None

    async def build_for_profile(self, profile_id, project_id, generation_id, chunks):
        return await (await self._adapter(profile_id)).build(project_id, generation_id, chunks)

    async def build(self, project_id, generation_id, chunks):
        profile_id = await self.active_profile_id()
        if profile_id is None:
            raise ModelConfigurationError(
                "embedding_profile_unavailable", "Embedding profile is unavailable"
            )
        return await self.build_for_profile(profile_id, project_id, generation_id, chunks)

    async def query_for_profile(self, profile_id, project_id, generation_id, query, limit):
        return await (await self._adapter(profile_id)).query(
            project_id, generation_id, query, limit
        )

    async def evict(self, project_id: str, generation_id: str) -> None:
        async with self._lock:
            adapters = tuple(self._adapters.values())
        for adapter in adapters:
            await adapter.evict(project_id, generation_id)

    async def invalidate_project(self, project_id: str) -> None:
        async with self._lock:
            adapters = tuple(self._adapters.values())
        for adapter in adapters:
            await adapter.invalidate_project(project_id)

    async def _adapter(self, profile_id: str) -> LlamaIndexSemanticIndex:
        if self._configuration is None:
            raise ModelConfigurationError(
                "embedding_profile_unavailable", "Embedding profile is unavailable"
            )
        profile = await self._configuration.embedding_runtime_profile(profile_id)
        key = (profile.profile_id, profile.revision)
        async with self._lock:
            current = self._adapters.get(key)
            if current is not None:
                return current
            settings = _EmbeddingSettings(
                model=profile.model,
                base_url=profile.base_url,
                api_key=SecretStr(profile.api_key),
                timeout_seconds=profile.timeout_seconds,
            )
            adapter = LlamaIndexSemanticIndex(
                self._repository,
                self._root,
                settings,
                batch_size=self._batch_size,
                chunk_profile_id=self._chunk_profile_id,
                embedding_dimension=profile.dimension,
                embedding_profile_id=profile.profile_id,
            )
            self._adapters = {
                item_key: item
                for item_key, item in self._adapters.items()
                if item_key[0] != profile.profile_id
            }
            self._adapters[key] = adapter
            return adapter
