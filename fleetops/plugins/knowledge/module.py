"""Knowledge plugin composition and lifecycle."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from fleetops.application.ports.audit import AuditPort
from fleetops.application.ports.knowledge import KnowledgeSourcePort
from fleetops.application.ports.plugin import ServiceKey
from fleetops.application.services.knowledge_service import KnowledgeService, KnowledgeSettings
from fleetops.config.application import KnowledgeEmbeddingSettings
from fleetops.infrastructure.knowledge.hybrid_search import HybridKnowledgeSearch
from fleetops.infrastructure.knowledge.audit import KnowledgeAuditWriter
from fleetops.infrastructure.knowledge.index_worker import KnowledgeIndexWorker
from fleetops.infrastructure.knowledge.llama_index_adapter import LlamaIndexSemanticIndex
from fleetops.infrastructure.knowledge.sqlite_repository import SQLiteKnowledgeRepository
from fleetops.infrastructure.retrieval.index_provider import SQLiteFTS5IndexProvider
from fleetops.plugins.contracts import PluginContribution, PluginDescriptor, PluginFactory, PluginHealth, ServiceBinding
from fleetops.plugins.knowledge.instructions import KNOWLEDGE_INSTRUCTION
from fleetops.plugins.knowledge.tools import ReadKnowledgeTool, SearchKnowledgeTool


KNOWLEDGE_SERVICE = ServiceKey[KnowledgeService]("knowledge.service", 1)
KNOWLEDGE_SOURCE = ServiceKey[KnowledgeSourcePort]("knowledge.source", 1)
KNOWLEDGE_EMBEDDING_SETTINGS = ServiceKey[KnowledgeEmbeddingSettings]("knowledge.embedding_settings", 1)
KNOWLEDGE_AUDIT = ServiceKey[AuditPort]("knowledge.audit", 1)
KNOWLEDGE_PLUGIN_DESCRIPTOR = PluginDescriptor(
    plugin_id="knowledge", display_name="Knowledge", owner="fleetops", contract_version=1,
    implementation_id="fleetops.knowledge", implementation_version="1.0.0", state_schema_version=1,
    requires=(KNOWLEDGE_SOURCE, KNOWLEDGE_EMBEDDING_SETTINGS, KNOWLEDGE_AUDIT), provides=(KNOWLEDGE_SERVICE,),
)


class KnowledgePluginConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    enabled: bool = True
    chunk_size_tokens: int = Field(default=512, ge=128, le=2048)
    chunk_overlap_tokens: int = Field(default=64, ge=0, le=512)
    embedding_batch_size: int = Field(default=32, ge=1, le=256)
    lexical_candidates: int = Field(default=20, ge=1, le=100)
    semantic_candidates: int = Field(default=20, ge=1, le=100)
    final_results: int = Field(default=5, ge=1, le=5)
    rrf_k: int = Field(default=60, ge=1, le=500)
    max_active_chunks_per_project: int = Field(default=10_000, ge=1, le=10_000)


class KnowledgePluginModule:
    descriptor = KNOWLEDGE_PLUGIN_DESCRIPTOR

    def __init__(self, config: KnowledgePluginConfig, data_dir: Path, *, source: KnowledgeSourcePort, embedding_settings: KnowledgeEmbeddingSettings, audit: AuditPort) -> None:
        self._config = config
        self._source = source
        self._audit = KnowledgeAuditWriter(audit)
        self._repository = SQLiteKnowledgeRepository(data_dir)
        chunk_profile = f"kcp_{config.chunk_size_tokens}_{config.chunk_overlap_tokens}"
        self._lexical = SQLiteFTS5IndexProvider(data_dir / "retrieval.sqlite3", namespace="knowledge")
        self._semantic = LlamaIndexSemanticIndex(self._repository, data_dir, embedding_settings, batch_size=config.embedding_batch_size, chunk_profile_id=chunk_profile)
        self._search = HybridKnowledgeSearch(self._repository, self._lexical, self._semantic, audit=self._audit, lexical_candidates=config.lexical_candidates, semantic_candidates=config.semantic_candidates, final_results=config.final_results, rrf_k=config.rrf_k)
        self._worker = KnowledgeIndexWorker(self._repository, source, self._semantic, self._search, self._audit, chunk_size_tokens=config.chunk_size_tokens, chunk_overlap_tokens=config.chunk_overlap_tokens, max_active_chunks=config.max_active_chunks_per_project)
        self._service = KnowledgeService(self._repository, source, self._search, self._worker, self._semantic, settings=KnowledgeSettings(config.enabled, chunk_profile, self._semantic.profile_id(embedding_settings, chunk_profile_id=chunk_profile)))
        self.contribution = PluginContribution(
            services=(ServiceBinding(KNOWLEDGE_SERVICE, self._service),),
            tools=(SearchKnowledgeTool(self._service), ReadKnowledgeTool(self._service)) if config.enabled else (),
            instructions=(KNOWLEDGE_INSTRUCTION,) if config.enabled else (),
        )

    @property
    def service(self) -> KnowledgeService: return self._service

    async def initialize(self) -> None:
        await self._repository.initialize()
        await self._source.collect_unreferenced(await self._repository.referenced_source_storage_keys())
        await self._search.initialize()
        for project_id, document_id in await self._repository.documents_requiring_profile_rebuild(
            self._service.settings.chunk_profile_id, self._service.settings.embedding_profile_id,
        ):
            await self._repository.rebuild_with_profiles(
                project_id, document_id,
                idempotency_key=f"profile-rebuild:{self._service.settings.chunk_profile_id}:{self._service.settings.embedding_profile_id}:{document_id}",
                chunk_profile_id=self._service.settings.chunk_profile_id,
                embedding_profile_id=self._service.settings.embedding_profile_id,
            )
        await self._worker.start()

    async def close(self) -> None:
        await self._worker.close()

    async def health(self) -> PluginHealth:
        if not self._config.enabled:
            return PluginHealth(status="ready", code="knowledge_disabled", safe_summary="Knowledge is disabled.", checked_at=datetime.now(timezone.utc))
        if self._audit.error_code is not None:
            return PluginHealth(status="degraded", code=self._audit.error_code, safe_summary="Knowledge is available, but audit persistence is temporarily unavailable.", checked_at=datetime.now(timezone.utc))
        if not self._semantic._settings.api_key.get_secret_value():
            return PluginHealth(status="degraded", code="knowledge_embedding_unconfigured", safe_summary="Keyword knowledge retrieval is available; semantic embedding is unconfigured.", checked_at=datetime.now(timezone.utc))
        if self._lexical.degraded:
            return PluginHealth(status="degraded", code="knowledge_fts_degraded", safe_summary="Knowledge indexing is degraded.", checked_at=datetime.now(timezone.utc))
        return PluginHealth(status="ready", code="knowledge_ready", safe_summary="Project knowledge retrieval is ready.", checked_at=datetime.now(timezone.utc))


class KnowledgePluginFactory:
    descriptor = KNOWLEDGE_PLUGIN_DESCRIPTOR
    config_model = KnowledgePluginConfig
    def create(self, config: BaseModel, services, data_dir: Path) -> KnowledgePluginModule:
        value = config if isinstance(config, KnowledgePluginConfig) else KnowledgePluginConfig.model_validate(config.model_dump(mode="json"))
        return KnowledgePluginModule(value, data_dir, source=services.require(KNOWLEDGE_SOURCE), embedding_settings=services.require(KNOWLEDGE_EMBEDDING_SETTINGS), audit=services.require(KNOWLEDGE_AUDIT))
