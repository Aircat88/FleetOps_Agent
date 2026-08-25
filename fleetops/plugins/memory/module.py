"""Memory plugin composition module."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from fleetops.application.ports.plugin import ServiceKey
from fleetops.application.services.memory_review_scheduler import MemoryReviewScheduler
from fleetops.application.services.memory_service import MemoryService, MemorySettings
from fleetops.infrastructure.memory.search_provider import MemorySearchProvider
from fleetops.infrastructure.memory.index_outbox import MemoryIndexOutboxWorker
from fleetops.infrastructure.memory.storage import MemoryStorage
from fleetops.infrastructure.retrieval.index_provider import SQLiteFTS5IndexProvider
from fleetops.plugins.contracts import (
    ModelInstruction, PluginContribution, PluginDescriptor, PluginHealth,
    PluginModule, PluginFactory, ServiceBinding,
)
from fleetops.plugins.memory.context import MemoryContextContributor
from fleetops.plugins.memory.events import MemoryRuntimeSubscriber
from fleetops.plugins.memory.instructions import (
    MEMORY_POLICY_INSTRUCTION, MEMORY_POLICY_PROMPT, REVIEW_POLICY_PROMPT,
    SELECTOR_PROMPT,
)
from fleetops.plugins.memory.tools import ProposeMemoryTool, ReadMemoryTool, SearchMemoryTool
from fleetops.plugins.memory.selector import ModelMemorySelector
from fleetops.plugins.memory.review_worker import SessionMemoryReviewWorker
from fleetops.llm.client import LLMClient
from fleetops.application.ports.memory import MemoryReviewSourcePort


MEMORY_SERVICE = ServiceKey[MemoryService]("memory.service", 1)
MEMORY_SELECTOR_LLM = ServiceKey[LLMClient]("fleetops.llm.selector", 1)
MEMORY_REVIEW_SOURCE = ServiceKey[MemoryReviewSourcePort]("fleetops.memory.review_source", 1)
MEMORY_PLUGIN_DESCRIPTOR = PluginDescriptor(
    plugin_id="memory",
    display_name="Memory",
    owner="fleetops",
    contract_version=1,
    implementation_id="fleetops.memory",
    implementation_version="1.0.0",
    state_schema_version=1,
    requires=(MEMORY_SELECTOR_LLM, MEMORY_REVIEW_SOURCE),
    provides=(MEMORY_SERVICE,),
)


def _prompt_audit_asset(role: str, prompt) -> dict[str, object]:
    return {
        "kind": "prompt",
        "role": role,
        "prompt_id": prompt.prompt_id,
        "runtime_version": prompt.runtime_version,
        "runtime_sha256": prompt.runtime_sha256,
        "token_budget": prompt.token_budget,
        "source_repo": prompt.source_repo,
        "source_commit_or_build": prompt.source_commit_or_build,
        "source_files_and_symbols": list(prompt.source_files_and_symbols),
        "source_sha256": list(prompt.source_sha256),
    }


class MemoryPluginConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    enabled: bool = True
    review_enabled: bool = True
    review_turn_interval: int = Field(default=5, ge=1, le=100)
    review_model_id: str = Field(default="default", min_length=1, max_length=128)
    review_input_tokens: int = Field(default=4_000, ge=256, le=20_000)
    review_output_tokens: int = Field(default=1_200, ge=64, le=4_000)
    review_timeout_seconds: float = Field(default=8.0, gt=0, le=60)
    recall_mode: Literal["deterministic", "hybrid"] = "hybrid"
    hint_deadline_ms: int = Field(default=50, ge=1, le=500)
    hint_max_items: int = Field(default=3, ge=1, le=8)
    hint_max_bytes: int = Field(default=1536, ge=1, le=2048)
    semantic_max_items: int = Field(default=5, ge=1, le=5)
    semantic_manifest_max_items: int = Field(default=200, ge=1, le=200)
    semantic_input_max_bytes: int = Field(default=20 * 1024, ge=1024, le=32 * 1024)
    semantic_item_max_bytes: int = Field(default=2048, ge=256, le=4096)
    semantic_output_tokens: int = Field(default=500, ge=64, le=1024)
    semantic_timeout_ms: int = Field(default=1500, ge=100, le=5000)
    review_daily_budget_tokens: int = Field(default=20_000, ge=1_000, le=200_000)


class MemoryPluginModule:
    descriptor = MEMORY_PLUGIN_DESCRIPTOR

    def __init__(
        self, config: MemoryPluginConfig, data_dir: Path,
        *, selector_llm: LLMClient | None = None,
        review_source: MemoryReviewSourcePort | None = None,
    ) -> None:
        self._config = config
        self._storage = MemoryStorage(data_dir)
        settings = MemorySettings(
            enabled=config.enabled, review_enabled=config.review_enabled,
            review_turn_interval=config.review_turn_interval, recall_mode=config.recall_mode,
            review_model_id=config.review_model_id,
            review_input_tokens=config.review_input_tokens,
            review_output_tokens=config.review_output_tokens,
            review_timeout_seconds=config.review_timeout_seconds,
            hint_deadline_ms=config.hint_deadline_ms, hint_max_items=config.hint_max_items,
            hint_max_bytes=config.hint_max_bytes, semantic_max_items=config.semantic_max_items,
            semantic_manifest_max_items=config.semantic_manifest_max_items,
            semantic_input_max_bytes=config.semantic_input_max_bytes,
            semantic_item_max_bytes=config.semantic_item_max_bytes,
            semantic_output_tokens=config.semantic_output_tokens,
            semantic_timeout_ms=config.semantic_timeout_ms,
        )
        self._service = MemoryService(
            self._storage.repository, settings=settings,
            source_resolver=review_source,
            activity_journal=self._storage.activity_journal,
        )
        self._index = SQLiteFTS5IndexProvider(data_dir / "retrieval.sqlite", namespace="memory")
        self._index_outbox = MemoryIndexOutboxWorker(self._storage.repository, self._index)
        self._scheduler = MemoryReviewScheduler(
            review_turn_interval=config.review_turn_interval,
            worker=(
                SessionMemoryReviewWorker(
                    review_source, self._service, selector_llm,
                    input_tokens=config.review_input_tokens,
                    output_tokens=config.review_output_tokens,
                    timeout_seconds=config.review_timeout_seconds,
                ).review
                if config.review_enabled and review_source is not None and selector_llm is not None
                else None
            ),
            journal=self._storage.review_journal,
            prompt_audit=(
                REVIEW_POLICY_PROMPT.prompt_id,
                REVIEW_POLICY_PROMPT.runtime_version,
                REVIEW_POLICY_PROMPT.runtime_sha256,
            ),
            daily_budget_tokens=config.review_daily_budget_tokens,
            review_reservation_tokens=config.review_input_tokens + config.review_output_tokens,
            review_model_id=config.review_model_id,
            review_input_tokens=config.review_input_tokens,
            review_output_tokens=config.review_output_tokens,
            review_timeout_seconds=config.review_timeout_seconds,
        )
        self._service.configure_review_scheduler(self._scheduler)
        self._search = MemorySearchProvider(self._storage.repository, self._index)
        self._service.configure_search_provider(self._search)
        selector = (
            ModelMemorySelector(self._service, selector_llm)
            if config.recall_mode == "hybrid" and selector_llm is not None else None
        )
        self._subscriber = MemoryRuntimeSubscriber(self._scheduler, enabled=self._service.is_enabled)
        active = config.enabled
        self.contribution = PluginContribution(
            services=(ServiceBinding(MEMORY_SERVICE, self._service),),
            tools=(
                SearchMemoryTool(self._service), ReadMemoryTool(self._service),
                ProposeMemoryTool(self._service),
            ) if active else (),
            instructions=(MEMORY_POLICY_INSTRUCTION,) if active else (),
            context_contributors=(MemoryContextContributor(
                self._search, selector=selector, recall_mode=config.recall_mode,
                enabled=self._service.is_enabled, max_attachments=config.hint_max_items,
                max_bytes=config.hint_max_bytes,
            ),) if active else (),
            event_subscribers=(self._subscriber,) if active and config.review_enabled else (),
            audit_assets=(
                _prompt_audit_asset("agent_policy", MEMORY_POLICY_PROMPT),
                _prompt_audit_asset("selector", SELECTOR_PROMPT),
                _prompt_audit_asset("review", REVIEW_POLICY_PROMPT),
                {
                    "kind": "context_contributor",
                    "id": "memory_hint",
                    "implementation_version": MEMORY_PLUGIN_DESCRIPTOR.implementation_version,
                    "trigger": "initial and subsequent agent request context passes",
                    "config": {
                        "recall_mode": config.recall_mode,
                        "hint_deadline_ms": config.hint_deadline_ms,
                        "hint_max_items": config.hint_max_items,
                        "hint_max_bytes": config.hint_max_bytes,
                        "semantic_manifest_max_items": config.semantic_manifest_max_items,
                        "semantic_input_max_bytes": config.semantic_input_max_bytes,
                        "semantic_item_max_bytes": config.semantic_item_max_bytes,
                        "semantic_output_tokens": config.semantic_output_tokens,
                        "semantic_timeout_ms": config.semantic_timeout_ms,
                    },
                },
            ) if active else (),
        )

    @property
    def service(self) -> MemoryService:
        return self._service

    @property
    def storage(self) -> MemoryStorage:
        return self._storage

    async def initialize(self) -> None:
        await self._storage.initialize()
        await self._index.initialize()
        await self._index_outbox.start()
        await self._scheduler.resume()

    async def close(self) -> None:
        await self._subscriber.cancel_and_drain()
        await self._index_outbox.close()
        await self._storage.close()

    async def health(self) -> PluginHealth:
        if not self._config.enabled:
            return PluginHealth(status="ready", code="memory_disabled", safe_summary="Memory is disabled.", checked_at=datetime.now(timezone.utc))
        if self._index.degraded:
            return PluginHealth(status="degraded", code="fts_tokenizer_unavailable", safe_summary="Memory facts are available; keyword retrieval is degraded.", checked_at=datetime.now(timezone.utc))
        return PluginHealth(status="ready", code="memory_ready", safe_summary="Governed Memory is ready.", checked_at=datetime.now(timezone.utc))


class MemoryPluginFactory:
    descriptor = MEMORY_PLUGIN_DESCRIPTOR
    config_model = MemoryPluginConfig

    def create(self, config: BaseModel, services, data_dir: Path) -> MemoryPluginModule:
        value = (config if isinstance(config, MemoryPluginConfig) else
                 MemoryPluginConfig.model_validate(config.model_dump(mode="json")))
        return MemoryPluginModule(
            value, data_dir,
            selector_llm=services.require(MEMORY_SELECTOR_LLM),
            review_source=services.require(MEMORY_REVIEW_SOURCE),
        )
