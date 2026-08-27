from __future__ import annotations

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


def service() -> tuple[KnowledgeService, Source, Repository, Worker]:
    source = Source()
    repository = Repository()
    worker = Worker()
    return (
        KnowledgeService(repository, source, object(), worker, object(), settings=KnowledgeSettings(True, "kcp_512_64", "kep_test")),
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
