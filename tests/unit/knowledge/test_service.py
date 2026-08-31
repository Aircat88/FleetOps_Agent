from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from fleetops.application.services.knowledge_service import KnowledgeService, KnowledgeServiceError, KnowledgeSettings
from fleetops.domain.knowledge import KnowledgeImportJob, KnowledgeJobStage, KnowledgeJobStatus, KnowledgeSourceSnapshot, SourcePreflight
from fleetops.plugins.knowledge.module import KNOWLEDGE_SERVICE
from fleetops.webui.auth import WebUITokenManager
from fleetops.webui.http_routes import knowledge_imports


class Source:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def preflight(self, attachment_id, actor_id):
        self.calls.append(("preflight", attachment_id))
        return SourcePreflight(attachment_id, f"{attachment_id}.md", "text/markdown", 8, attachment_id * 64)

    async def persist(self, attachment_id, actor_id):
        self.calls.append(("persist", attachment_id))
        return KnowledgeSourceSnapshot(attachment_id * 64, f"sources/{attachment_id}.bin", "text/markdown", 8, f"{attachment_id}.md", datetime.now(timezone.utc))


class Repository:
    def __init__(self) -> None:
        self.keys: list[str] = []

    async def duplicate_document_id(self, project_id, source_sha256):
        return None

    async def create_import(self, access, *, source, title, replace_document_id, idempotency_key, chunk_profile_id, embedding_profile_id):
        self.keys.append(idempotency_key)
        return KnowledgeImportJob(
            f"kjob_{len(self.keys)}", access.project_id, f"kdoc_{len(self.keys)}", f"kver_{len(self.keys)}",
            "queued", "queued", 0, 0, None, datetime.now(timezone.utc), datetime.now(timezone.utc),
        )


class Worker:
    def __init__(self) -> None:
        self.notified = False

    def notify(self) -> None:
        self.notified = True


class Semantic:
    async def active_profile_id(self):
        return "kep_test"


def service() -> tuple[KnowledgeService, Source, Repository, Worker]:
    source = Source()
    repository = Repository()
    worker = Worker()
    return (
        KnowledgeService(repository, source, object(), worker, Semantic(), settings=KnowledgeSettings(True, "kcp_512_64", "kep_test")),
        source, repository, worker,
    )


@pytest.mark.asyncio
async def test_batch_import_runs_preflight_for_every_attachment_before_persisting() -> None:
    knowledge, source, repository, worker = service()
    jobs = await knowledge.create_imports(
        SimpleNamespace(project_id="project-a", actor_id="actor-a"), attachment_ids=("a", "b"),
        idempotency_key="request-key",
    )

    assert [call for call in source.calls if call[0] == "preflight"] == [("preflight", "a"), ("preflight", "b")]
    assert [call for call in source.calls if call[0] == "persist"] == [("persist", "a"), ("persist", "b")]
    assert repository.keys == ["request-key:0", "request-key:1"]
    assert len(jobs) == 2 and worker.notified is True


@pytest.mark.asyncio
async def test_batch_import_cannot_bypass_attachment_count_or_uniqueness_limits() -> None:
    knowledge, source, _, worker = service()
    access = SimpleNamespace(project_id="project-a", actor_id="actor-a")

    with pytest.raises(KnowledgeServiceError) as too_many:
        await knowledge.create_imports(access, attachment_ids=tuple(str(index) for index in range(17)), idempotency_key="too-many")
    with pytest.raises(KnowledgeServiceError) as duplicate:
        await knowledge.create_imports(access, attachment_ids=("a", "a"), idempotency_key="duplicate")

    assert too_many.value.code == duplicate.value.code == "invalid_request"
    assert source.calls == [] and worker.notified is False


class GatewayKnowledgeService:
    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    async def create_imports(self, access, *, attachment_ids, title, replace_document_id, idempotency_key):
        self.calls.append(attachment_ids)
        if len(attachment_ids) > 16:
            raise KnowledgeServiceError("invalid_request", "Choose one or more unique staged files.")
        now = datetime.now(timezone.utc)
        return (KnowledgeImportJob("kjob_gateway", access.project_id, "kdoc_gateway", "kver_gateway", KnowledgeJobStage.QUEUED, KnowledgeJobStatus.QUEUED, 0, 0, None, now, now),)


def test_gateway_import_uses_the_batch_service_boundary() -> None:
    service = GatewayKnowledgeService()
    tokens = WebUITokenManager()
    issued = tokens.issue()

    class Registry:
        def require(self, key):
            assert key == KNOWLEDGE_SERVICE
            return service

    class Projects:
        async def access_context(self, **values):
            return SimpleNamespace(project_id=values["project_id"], actor_id=values["actor_id"])

    application = SimpleNamespace(plugin_registry=Registry(), projects=Projects())
    app = Starlette(routes=[Route("/imports", knowledge_imports, methods=["POST"])])
    app.state.gateway = SimpleNamespace(application=application, tokens=tokens, actor_id="actor-a", environment_id="demo")
    headers = {"Authorization": f"Bearer {issued.value}", "Idempotency-Key": "gateway-import-key"}

    with TestClient(app) as client:
        accepted = client.post("/imports", headers=headers, json={"project_id": "project-a", "attachment_ids": ["a", "b"]})
        rejected = client.post("/imports", headers={**headers, "Idempotency-Key": "gateway-too-many"}, json={"project_id": "project-a", "attachment_ids": [str(index) for index in range(17)]})

    assert accepted.status_code == 202
    assert service.calls[0] == ("a", "b")
    assert rejected.status_code == 422
    assert rejected.json()["error"]["code"] == "invalid_request"


class EmbeddingRepository:
    def __init__(self) -> None:
        self.projects = ("project-a",)
        self.scheduled: list[tuple[str, str]] = []

    async def projects_requiring_profile_rebuild(self, profile_id):
        return self.projects

    async def profile_rebuild_in_progress(self, profile_id):
        return bool(self.scheduled and self.projects)

    async def schedule_projection_rebuild(self, project_id, *, reason, embedding_profile_id=None):
        self.scheduled.append((project_id, embedding_profile_id))


class ModelConfiguration:
    def __init__(self) -> None:
        self.pending = None
        self.active = None

    async def provider_catalog(self):
        return {
            "providers": [{
                "provider_id": "provider-a", "display_name": "Provider A", "enabled": True,
                "models": [{
                    "profile_id": "embedding-a", "kind": "embedding", "enabled": True,
                    "status": "active", "display_name": "Embedding A",
                    "request_model_id": "embedding-a", "revision": 3,
                    "capabilities": {"embedding_dimension": 1536},
                }],
            }],
            "state": {
                "active_embedding_profile_id": self.active,
                "pending_embedding_profile_id": self.pending,
            },
        }

    async def select_pending_embedding(self, profile_id, body):
        assert body["expected_revision"] == 3
        self.pending = profile_id

    async def embedding_runtime_profile(self, profile_id):
        assert profile_id == "embedding-a"
        return object()

    async def activate_pending_embedding(self, profile_id, body):
        assert self.pending == profile_id
        assert body["expected_revision"] == 3
        self.active = profile_id
        self.pending = None

    async def state(self):
        return {"pending_embedding_profile_id": self.pending}


@pytest.mark.asyncio
async def test_embedding_profile_activates_only_after_project_generation_is_ready() -> None:
    repository = EmbeddingRepository()
    configuration = ModelConfiguration()
    worker = Worker()
    knowledge = KnowledgeService(
        repository, object(), object(), worker, object(),
        settings=KnowledgeSettings(True, "kcp_512_64", ""),
        model_configuration=configuration,
    )

    selected = await knowledge.select_embedding_profile("embedding-a")
    assert selected["pending_profile_id"] == "embedding-a"
    _, jobs = await knowledge.apply_pending_embedding_profile()
    assert jobs == ()
    assert repository.scheduled == [("project-a", "embedding-a")]
    assert configuration.active is None

    repository.projects = ()
    await asyncio.sleep(0.6)
    assert configuration.active == "embedding-a"
    assert configuration.pending is None
    await knowledge.close()
