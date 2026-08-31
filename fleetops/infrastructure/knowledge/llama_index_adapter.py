"""LlamaIndex-only semantic projection for the Knowledge plugin."""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
import shutil
from typing import Any

from llama_index.core import StorageContext, VectorStoreIndex, load_index_from_storage
from llama_index.core.schema import TextNode
from llama_index.embeddings.openai import OpenAIEmbedding

from fleetops.domain.knowledge import KnowledgeChunk, SemanticBuildResult, SemanticCandidate
from fleetops.infrastructure.knowledge.sqlite_repository import KnowledgeRepositoryError, SQLiteKnowledgeRepository


class LlamaIndexSemanticIndex:
    """Builds isolated project generations and never treats JSON metadata as authority."""

    def __init__(
        self,
        repository: SQLiteKnowledgeRepository,
        root: Path,
        settings,
        *,
        batch_size: int = 32,
        chunk_profile_id: str = "",
        embedding_dimension: int = 1536,
        embedding_model: Any | None = None,
        embedding_profile_id: str | None = None,
    ) -> None:
        if not 1 <= embedding_dimension <= 100_000:
            raise ValueError("embedding_dimension must be between 1 and 100000")
        self._repository = repository
        self._root = Path(root).resolve()
        self._settings = settings
        self._batch_size = batch_size
        self._embedding_dimension = embedding_dimension
        self._embedding_profile_id = embedding_profile_id or self.profile_id(
            settings, chunk_profile_id=chunk_profile_id,
            embedding_dimension=embedding_dimension,
        )
        self._embedding = embedding_model or OpenAIEmbedding(
            model_name=settings.model,
            api_key=settings.api_key.get_secret_value(),
            api_base=str(settings.base_url),
            timeout=settings.timeout_seconds,
            max_retries=3,
            embed_batch_size=batch_size,
            num_workers=2,
            reuse_client=True,
        )
        self._indices: dict[tuple[str, str], VectorStoreIndex] = {}
        self._lock = asyncio.Lock()

    @staticmethod
    def profile_id(
        settings, *, chunk_profile_id: str = "", embedding_dimension: int = 1536
    ) -> str:
        payload = f"{settings.model}\x1f{settings.base_url}\x1f{embedding_dimension}\x1f{chunk_profile_id}"
        return "kep_" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]

    async def build(self, project_id: str, generation_id: str, chunks: tuple[KnowledgeChunk, ...]) -> SemanticBuildResult:
        if len(chunks) > 10_000:
            raise KnowledgeRepositoryError("knowledge_capacity_exceeded", "A project cannot activate more than 10,000 knowledge chunks.")
        if not chunks:
            raise KnowledgeRepositoryError("knowledge_empty", "Knowledge source has no chunks to index.")
        cached = await self._repository.cached_embeddings(tuple(item.text_sha256 for item in chunks), self._embedding_profile_id)
        nodes: list[TextNode] = []
        missing: list[tuple[KnowledgeChunk, TextNode]] = []
        for chunk in chunks:
            node = TextNode(
                id_=chunk.chunk_id, text=chunk.embedding_text, embedding=cached.get(chunk.text_sha256),
                metadata={"document_id": chunk.document_id, "version_id": chunk.version_id,
                          "chunk_id": chunk.chunk_id, "title": chunk.title, "location": chunk.location_label},
                excluded_embed_metadata_keys=["document_id", "version_id", "chunk_id"],
                excluded_llm_metadata_keys=["document_id", "version_id", "chunk_id"],
            )
            nodes.append(node)
            if node.embedding is None:
                missing.append((chunk, node))
        for offset in range(0, len(missing), self._batch_size):
            batch = missing[offset:offset + self._batch_size]
            vectors = await self._embedding.aget_text_embedding_batch([node.get_content() for _, node in batch], show_progress=False)
            if len(vectors) != len(batch):
                raise KnowledgeRepositoryError("embedding_response_invalid")
            for (chunk, node), vector in zip(batch, vectors, strict=True):
                vector_tuple = tuple(float(value) for value in vector)
                self._validate_dimension(vector_tuple)
                node.embedding = vector_tuple
                await self._repository.put_cached_embedding(chunk.text_sha256, self._embedding_profile_id, vector_tuple)
        project_key = hashlib.sha256(project_id.encode("utf-8")).hexdigest()[:24]
        relative = f"vector/{project_key}/{generation_id}"
        target = (self._root / relative).resolve()
        if self._root not in target.parents:
            raise KnowledgeRepositoryError("knowledge_index_path_invalid")
        staging = target.with_name("." + generation_id + ".staging")
        if staging.exists():
            await asyncio.to_thread(shutil.rmtree, staging)
        try:
            index = await asyncio.to_thread(self._build_sync, nodes, generation_id, staging)
            # The reload check prevents publishing an incomplete persistence directory.
            reloaded = await asyncio.to_thread(self._load_sync, staging, generation_id)
            if len(reloaded.docstore.docs) != len(nodes):
                raise KnowledgeRepositoryError("knowledge_index_corrupt")
            sentinel = await reloaded.as_retriever(similarity_top_k=1).aretrieve(nodes[0].get_content())
            if not sentinel or str(sentinel[0].node.node_id) not in {node.node_id for node in nodes}:
                raise KnowledgeRepositoryError("knowledge_index_corrupt")
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                await asyncio.to_thread(shutil.rmtree, target)
            await asyncio.to_thread(staging.replace, target)
            async with self._lock:
                self._indices[(project_id, generation_id)] = index
            return SemanticBuildResult(
                generation_id, relative, len(nodes), self._embedding_dimension,
                embedding_profile_id=self._embedding_profile_id,
                embedding_cache_hits=len(nodes) - len(missing),
                embedding_cache_misses=len(missing),
            )
        except Exception:
            if staging.exists():
                await asyncio.to_thread(shutil.rmtree, staging)
            raise

    def _build_sync(self, nodes: list[TextNode], generation_id: str, staging: Path) -> VectorStoreIndex:
        index = VectorStoreIndex(nodes=nodes, embed_model=self._embedding, use_async=False, insert_batch_size=2048, show_progress=False)
        index.set_index_id(generation_id)
        index.storage_context.persist(persist_dir=str(staging))
        return index

    def _load_sync(self, directory: Path, generation_id: str) -> VectorStoreIndex:
        storage = StorageContext.from_defaults(persist_dir=str(directory))
        return load_index_from_storage(storage, index_id=generation_id, embed_model=self._embedding)

    async def query(self, project_id: str, generation_id: str, query: str, limit: int) -> tuple[SemanticCandidate, ...]:
        if not query.strip() or limit <= 0:
            return ()
        key = (project_id, generation_id)
        async with self._lock:
            index = self._indices.get(key)
            if index is None:
                project_key = hashlib.sha256(project_id.encode("utf-8")).hexdigest()[:24]
                directory = (self._root / "vector" / project_key / generation_id).resolve()
                if self._root not in directory.parents or not directory.is_dir():
                    raise KnowledgeRepositoryError("knowledge_index_missing")
                try:
                    index = await asyncio.to_thread(self._load_sync, directory, generation_id)
                except Exception as exc:
                    raise KnowledgeRepositoryError("knowledge_index_corrupt") from exc
                self._indices[key] = index
        try:
            values = await index.as_retriever(similarity_top_k=min(20, limit)).aretrieve(query[:512])
        except Exception as exc:
            raise KnowledgeRepositoryError("semantic_unavailable") from exc
        return tuple(SemanticCandidate(chunk_id=str(item.node.node_id), score=float(item.score or 0.0)) for item in values)

    async def evict(self, project_id: str, generation_id: str) -> None:
        async with self._lock:
            self._indices.pop((project_id, generation_id), None)

    async def invalidate_project(self, project_id: str) -> None:
        """Remove all disposable vector projections after a permanent source purge."""
        project_key = hashlib.sha256(project_id.encode("utf-8")).hexdigest()[:24]
        directory = (self._root / "vector" / project_key).resolve()
        if self._root not in directory.parents:
            raise KnowledgeRepositoryError("knowledge_index_path_invalid")
        async with self._lock:
            for key in tuple(self._indices):
                if key[0] == project_id:
                    self._indices.pop(key, None)
            if directory.exists():
                await asyncio.to_thread(shutil.rmtree, directory)

    def _validate_dimension(self, vector: tuple[float, ...]) -> None:
        if len(vector) != self._embedding_dimension:
            raise KnowledgeRepositoryError("embedding_dimension_invalid", "The configured embedding endpoint returned an unsupported vector dimension.")
