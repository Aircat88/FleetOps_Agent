"""Project-authorized use cases for imported Knowledge."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from uuid import uuid4

from fleetops.domain.knowledge import KnowledgeImportJob


class KnowledgeServiceError(RuntimeError):
    def __init__(self, code: str, safe_message: str) -> None:
        self.code = code
        self.safe_message = safe_message
        super().__init__(safe_message)


@dataclass(frozen=True, slots=True)
class KnowledgeSettings:
    enabled: bool
    chunk_profile_id: str
    embedding_profile_id: str


class KnowledgeService:
    def __init__(
        self, repository, source, search, worker, semantic, *, settings: KnowledgeSettings,
        model_configuration=None,
    ) -> None:
        self._repository = repository
        self._source = source
        self._search = search
        self._worker = worker
        self._semantic = semantic
        self._model_configuration = model_configuration
        self._activation_tasks: dict[str, asyncio.Task[None]] = {}
        self.settings = settings

    async def preflight(self, access, attachment_ids: tuple[str, ...], *, replace_document_id: str | None = None) -> tuple[object, ...]:
        self._enabled(access)
        if not attachment_ids or len(attachment_ids) > 16 or len(set(attachment_ids)) != len(attachment_ids):
            raise KnowledgeServiceError("invalid_request", "Choose one or more unique staged files.")
        try:
            values = [await self._source.preflight(value, access.actor_id) for value in attachment_ids]
            values = [replace(
                value,
                duplicate_document_id=await self._repository.duplicate_document_id(access.project_id, value.source_sha256),
            ) for value in values]
        except Exception as exc:
            raise self._map_error(exc) from exc
        if replace_document_id and len(values) != 1:
            raise KnowledgeServiceError("knowledge_replace_count_invalid", "Replacing a document requires exactly one file.")
        return tuple(values)

    async def create_import(self, access, *, attachment_id: str, title: str = "", replace_document_id: str | None = None, idempotency_key: str) -> KnowledgeImportJob:
        jobs = await self.create_imports(
            access, attachment_ids=(attachment_id,), title=title,
            replace_document_id=replace_document_id, idempotency_key=idempotency_key,
        )
        return jobs[0]

    async def create_imports(self, access, *, attachment_ids: tuple[str, ...], title: str = "", replace_document_id: str | None = None, idempotency_key: str) -> tuple[KnowledgeImportJob, ...]:
        self._enabled(access)
        preflight = await self.preflight(access, attachment_ids, replace_document_id=replace_document_id)
        try:
            snapshots = [await self._source.persist(item.attachment_id, access.actor_id) for item in preflight]
            embedding_profile_id = await self._semantic.active_profile_id()
            if embedding_profile_id is None:
                embedding_profile_id = "knowledge-embedding-unconfigured"
            jobs = []
            for index, snapshot in enumerate(snapshots):
                jobs.append(await self._repository.create_import(
                    access, source=snapshot, title=title or snapshot.display_name,
                    replace_document_id=replace_document_id, idempotency_key=f"{idempotency_key}:{index}",
                    chunk_profile_id=self.settings.chunk_profile_id,
                    embedding_profile_id=embedding_profile_id,
                ))
            self._worker.notify()
            return tuple(jobs)
        except Exception as exc:
            raise self._map_error(exc) from exc

    async def embedding_configuration(self) -> dict[str, object]:
        if self._model_configuration is None:
            return {
                "active_profile_id": None,
                "pending_profile_id": None,
                "profiles": [],
                "rebuild_required": 0,
                "applying": False,
            }
        catalog = await self._model_configuration.provider_catalog()
        profiles = []
        for provider in catalog["providers"]:
            if not provider["enabled"]:
                continue
            for profile in provider["models"]:
                if profile["kind"] != "embedding" or not profile["enabled"] or profile["status"] != "active":
                    continue
                profiles.append({
                    "profile_id": profile["profile_id"],
                    "provider_id": provider["provider_id"],
                    "provider_label": provider["display_name"],
                    "display_name": profile["display_name"],
                    "request_model_id": profile["request_model_id"],
                    "dimension": int(profile["capabilities"]["embedding_dimension"]),
                    "revision": profile["revision"],
                })
        state = catalog["state"]
        pending = state["pending_embedding_profile_id"]
        target = pending or state["active_embedding_profile_id"]
        rebuild_required = 0
        applying = False
        if target:
            rebuild_required = len(
                await self._repository.projects_requiring_profile_rebuild(str(target))
            )
        if pending:
            applying = await self._repository.profile_rebuild_in_progress(str(pending))
        return {
            "active_profile_id": state["active_embedding_profile_id"],
            "pending_profile_id": pending,
            "profiles": profiles,
            "rebuild_required": rebuild_required,
            "applying": applying,
        }

    async def select_embedding_profile(self, profile_id: str) -> dict[str, object]:
        if self._model_configuration is None:
            raise KnowledgeServiceError("embedding_profile_unavailable", "Embedding model registry is unavailable.")
        configuration = await self.embedding_configuration()
        profile = next(
            (item for item in configuration["profiles"] if item["profile_id"] == profile_id),
            None,
        )
        if profile is None:
            raise KnowledgeServiceError("embedding_profile_unavailable", "Choose an enabled embedding model.")
        try:
            await self._model_configuration.select_pending_embedding(profile_id, {
                "operation_id": f"knowledge-select-embedding-{uuid4().hex}",
                "expected_revision": profile["revision"],
            })
        except Exception as exc:
            raise self._map_error(exc) from exc
        return await self.embedding_configuration()

    async def apply_pending_embedding_profile(self) -> tuple[dict[str, object], tuple[KnowledgeImportJob, ...]]:
        if self._model_configuration is None:
            raise KnowledgeServiceError("embedding_profile_unavailable", "Embedding model registry is unavailable.")
        configuration = await self.embedding_configuration()
        profile_id = configuration["pending_profile_id"]
        profile = next(
            (item for item in configuration["profiles"] if item["profile_id"] == profile_id),
            None,
        )
        if profile is None:
            raise KnowledgeServiceError("embedding_profile_not_pending", "Choose an embedding model first.")
        try:
            await self._model_configuration.embedding_runtime_profile(str(profile_id))
            project_ids = await self._repository.projects_requiring_profile_rebuild(
                str(profile_id)
            )
            for project_id in project_ids:
                await self._repository.schedule_projection_rebuild(
                    project_id,
                    reason=f"embedding_profile:{profile_id}",
                    embedding_profile_id=str(profile_id),
                )
            jobs: tuple[KnowledgeImportJob, ...] = ()
        except Exception as exc:
            raise self._map_error(exc) from exc
        if project_ids:
            self._worker.notify()
            for current in self._activation_tasks.values():
                current.cancel()
            self._activation_tasks.clear()
            self._activation_tasks[str(profile_id)] = asyncio.create_task(
                self._activate_after_rebuild(str(profile_id), int(profile["revision"])),
                name=f"knowledge-embedding-activation-{profile_id}",
            )
        else:
            await self._activate_embedding(str(profile_id), int(profile["revision"]))
        return await self.embedding_configuration(), jobs

    async def close(self) -> None:
        tasks = tuple(self._activation_tasks.values())
        self._activation_tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _activate_after_rebuild(
        self, profile_id: str, revision: int
    ) -> None:
        try:
            while True:
                remaining = await self._repository.projects_requiring_profile_rebuild(profile_id)
                if not remaining:
                    state = await self._model_configuration.state()
                    if state["pending_embedding_profile_id"] == profile_id:
                        await self._activate_embedding(profile_id, revision)
                    return
                await asyncio.sleep(0.5)
        finally:
            self._activation_tasks.pop(profile_id, None)

    async def _activate_embedding(self, profile_id: str, revision: int) -> None:
        assert self._model_configuration is not None
        try:
            await self._model_configuration.activate_pending_embedding(profile_id, {
                "operation_id": f"knowledge-activate-embedding-{uuid4().hex}",
                "expected_revision": revision,
            })
        except Exception as exc:
            raise self._map_error(exc) from exc

    async def import_job(self, access, job_id: str):
        self._enabled(access)
        try:
            return await self._repository.job(access.project_id, job_id)
        except Exception as exc:
            raise self._map_error(exc) from exc

    async def documents(self, access, *, status: str | None = None, media_type: str | None = None, query: str = ""):
        self._enabled(access)
        try:
            return await self._repository.list_documents(access.project_id, status=status, media_type=media_type, query=query)
        except Exception as exc:
            raise self._map_error(exc) from exc

    async def document_detail(self, access, document_id: str):
        self._enabled(access)
        try:
            return await self._repository.document_detail(access.project_id, document_id)
        except Exception as exc:
            raise self._map_error(exc) from exc

    async def search(self, access, query: str, *, limit: int = 5):
        self._enabled(access)
        if not query.strip():
            raise KnowledgeServiceError("invalid_request", "Search text is required.")
        try:
            return await self._search.search(access, query, limit=limit)
        except Exception as exc:
            raise self._map_error(exc) from exc

    async def read(self, access, citation_id: str):
        self._enabled(access)
        try:
            result = await self._repository.read_citation(access.project_id, citation_id)
        except Exception as exc:
            raise self._map_error(exc) from exc
        if result is None:
            raise KnowledgeServiceError("knowledge_not_found", "Knowledge citation was not found in the current project.")
        return result

    async def archive(self, access, document_id: str) -> None:
        self._enabled(access)
        try:
            await self._repository.archive(access.project_id, document_id)
            await self._repository.schedule_projection_rebuild(access.project_id, reason="archive")
            await self._search.rebuild(access.project_id)
            self._worker.notify()
        except Exception as exc:
            raise self._map_error(exc) from exc

    async def idempotency_response(self, access, *, operation: str, key: str) -> dict[str, object] | None:
        self._enabled(access)
        if not key or len(key) > 200:
            raise KnowledgeServiceError("idempotency_required", "Idempotency-Key is required.")
        try:
            return await self._repository.idempotency_response(access.project_id, operation, key)
        except Exception as exc:
            raise self._map_error(exc) from exc

    async def save_idempotency_response(self, access, *, operation: str, key: str, response: dict[str, object]) -> None:
        self._enabled(access)
        try:
            await self._repository.save_idempotency_response(access.project_id, operation, key, response)
        except Exception as exc:
            raise self._map_error(exc) from exc

    async def restore(self, access, document_id: str, *, idempotency_key: str) -> KnowledgeImportJob:
        self._enabled(access)
        try:
            job = await self._repository.restore(access.project_id, document_id, idempotency_key=idempotency_key)
            self._worker.notify()
            return job
        except Exception as exc:
            raise self._map_error(exc) from exc

    async def rebuild(self, access, document_id: str, *, idempotency_key: str) -> KnowledgeImportJob:
        self._enabled(access)
        try:
            job = await self._repository.rebuild(access.project_id, document_id, idempotency_key=idempotency_key)
            self._worker.notify()
            return job
        except Exception as exc:
            raise self._map_error(exc) from exc

    async def purge(self, access, document_id: str, *, confirmation: str) -> None:
        self._enabled(access)
        if confirmation != document_id:
            raise KnowledgeServiceError("knowledge_purge_confirmation", "Enter the exact document ID to permanently delete it.")
        try:
            snapshots = await self._repository.purge(access.project_id, document_id)
            for snapshot in snapshots:
                await self._source.purge(snapshot)
            await self._repository.schedule_projection_rebuild(access.project_id, reason="purge")
            await self._search.rebuild(access.project_id)
            self._worker.notify()
        except Exception as exc:
            raise self._map_error(exc) from exc

    def _enabled(self, access) -> None:
        if not self.settings.enabled:
            raise KnowledgeServiceError("knowledge_disabled", "Knowledge is disabled for this project session.")
        if access is None or not getattr(access, "project_id", ""):
            raise KnowledgeServiceError("knowledge_scope_denied", "Knowledge requires a trusted active project.")

    @staticmethod
    def _map_error(exc: Exception) -> KnowledgeServiceError:
        code = getattr(exc, "code", "knowledge_storage_unavailable")
        messages = {
            "knowledge_not_found": "Knowledge document was not found in the current project.",
            "knowledge_duplicate": "This file is already imported in the current project.",
            "knowledge_capacity_exceeded": "This import would exceed the project knowledge capacity.",
            "knowledge_source_missing": "The managed source file is unavailable.",
            "knowledge_text_empty": "The file has no extractable text.",
            "knowledge_pdf_parser_unavailable": "PDF import requires the PDF parser dependency. Reinstall Knowledge and try again.",
            "knowledge_document_archived": "Archived knowledge cannot be published; restore it before rebuilding.",
            "knowledge_type_unsupported": "This file type cannot be used as knowledge.",
            "knowledge_file_too_large": "Knowledge files are limited to 20 MiB.",
            "embedding_profile_unavailable": "The selected embedding model is unavailable.",
            "embedding_provider_unavailable": "The selected embedding provider is unavailable.",
            "embedding_profile_not_pending": "Choose an embedding model before applying it.",
            "credential_unavailable": "The selected embedding provider API key cannot be read.",
        }
        return KnowledgeServiceError(code, messages.get(code, "Knowledge processing is temporarily unavailable."))
