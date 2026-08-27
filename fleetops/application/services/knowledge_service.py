"""Project-authorized use cases for imported Knowledge."""

from __future__ import annotations

from dataclasses import dataclass, replace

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
    def __init__(self, repository, source, search, worker, semantic, *, settings: KnowledgeSettings) -> None:
        self._repository = repository
        self._source = source
        self._search = search
        self._worker = worker
        self._semantic = semantic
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
            jobs = []
            for index, snapshot in enumerate(snapshots):
                jobs.append(await self._repository.create_import(
                    access, source=snapshot, title=title or snapshot.display_name,
                    replace_document_id=replace_document_id, idempotency_key=f"{idempotency_key}:{index}",
                    chunk_profile_id=self.settings.chunk_profile_id,
                    embedding_profile_id=self.settings.embedding_profile_id,
                ))
            self._worker.notify()
            return tuple(jobs)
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
        }
        return KnowledgeServiceError(code, messages.get(code, "Knowledge processing is temporarily unavailable."))
