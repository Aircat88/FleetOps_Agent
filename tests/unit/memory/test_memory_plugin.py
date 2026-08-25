from __future__ import annotations

import json
from pathlib import Path
import re
import sqlite3
from types import SimpleNamespace

import pytest

from fleetops.agent_runtime.budgets import BudgetLimits, BudgetTracker
from fleetops.agent_runtime.run_context import RunContext
from fleetops.application.services.capability_analysis import FleetOpsPermissionRequestFactory
from fleetops.application.services.policy_service import FleetOpsPolicy
from fleetops.agents.fleetops.tool_calls import ToolCallStatus
from fleetops.bootstrap.application import build_fleetops_application
from fleetops.config.application import FleetOpsSettings
from fleetops.domain.memory import MemoryCandidateStatus
from fleetops.domain.project import ProjectAccessContext
from fleetops.infrastructure.shell.tree_sitter_bash import TreeSitterBashParser
from fleetops.llm.types import (
    FinishReason,
    LLMRequest,
    LLMResponse,
    LLMRole,
    LLMToolCall,
    ModelCapabilities,
    TokenUsage,
)
from fleetops.plugins.memory.module import MemoryPluginConfig, MemoryPluginModule
from fleetops.plugins.memory.tools import ProposeMemoryTool
from fleetops.testing.fake_event_sink import MemoryEventSink
from fleetops.testing.fake_llm import response_events
from fleetops.testing.fake_ports import FakeRedactor, MemoryArtifactStore, MemoryAuditPort
from fleetops.tools.core.registry import ToolRegistry
from fleetops.tools.core.runtime import ToolRuntime
from fleetops.tools.core.types import ToolCallIntent, ToolStatus
from tests.conftest import make_spec
from tests.fixtures.projects import create_project


class _CandidateService:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    async def propose(self, access, **values):
        self.calls.append({"access": access, **values})
        return SimpleNamespace(
            candidate_id="candidate-1",
            title="Concise replies",
            status=MemoryCandidateStatus.PENDING,
            revision=1,
            content_hash="a" * 64,
        )


class _UnusedTargetResolver:
    async def resolve(self, request):
        raise AssertionError(f"unexpected target resolution: {request}")


def _session_settings(tmp_path: Path) -> FleetOpsSettings:
    return FleetOpsSettings(
        workspace_root=tmp_path / "workspace",
        app_data_root=tmp_path / "app-data",
        session_db_path=tmp_path / "sessions.sqlite3",
        artifact_root=tmp_path / "artifacts",
        credential_store_path=tmp_path / "credentials.json",
        audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl",
        trace_enabled=False,
        _env_file=None,
    )


def _tool_response(call: LLMToolCall) -> LLMResponse:
    return LLMResponse(
        tool_calls=(call,),
        usage=TokenUsage(input_tokens=4, output_tokens=3),
        finish_reason=FinishReason.TOOL_CALLS,
        model="fake-model",
        latency_ms=1,
    )


class _RememberingLLM:
    model_id = "fake-model"
    capabilities = ModelCapabilities(True, False, True, 128_000)

    def __init__(self) -> None:
        self.requests: list[LLMRequest] = []
        self.source_id: str | None = None

    async def stream(self, request: LLMRequest):
        self.requests.append(request)
        call_number = len(self.requests)
        if call_number == 1:
            response = _tool_response(LLMToolCall(
                id="complete-initial",
                name="fleetops_submit_completion",
                arguments_json=json.dumps({"outcome": "informational", "answer": "Ready."}),
            ))
        elif call_number == 2:
            source_context = next(
                item.content for item in request.messages
                if item.role is LLMRole.SYSTEM
                and (item.content or "").startswith("Host-authorized memory sources")
            )
            match = re.search(r"`(session-message:[^`]+)`", source_context or "")
            assert match is not None
            self.source_id = match.group(1)
            response = _tool_response(LLMToolCall(
                id="propose-memory",
                name="propose_memory",
                arguments_json=json.dumps({
                    "kind": "user_preference",
                    "title": "Concise replies",
                    "content": "The user prefers concise replies.",
                    "applicable_conditions": "When responding to this user.",
                    "source_ids": [self.source_id],
                    "reason": "The user explicitly asked to remember this preference.",
                }),
            ))
        elif call_number == 3:
            response = _tool_response(LLMToolCall(
                id="complete-memory",
                name="fleetops_submit_completion",
                arguments_json=json.dumps({
                    "outcome": "success",
                    "answer": "I proposed a memory candidate for your confirmation.",
                }),
            ))
        else:
            raise AssertionError(f"unexpected model call {call_number}")
        for event in response_events(response):
            yield event


@pytest.mark.asyncio
async def test_memory_plugin_owns_application_data_and_closes_scheduler(tmp_path: Path) -> None:
    module = MemoryPluginModule(MemoryPluginConfig(), tmp_path / "plugins" / "memory")
    await module.initialize()
    access = ProjectAccessContext("actor", "project", "session", "env", str(tmp_path.resolve()), 1)
    assert module.storage.path == (tmp_path / "plugins" / "memory" / "memory.sqlite").resolve()
    assert module.contribution.context_contributors[0].contributor_id == "memory_hint"
    assert module.contribution.event_subscribers[0].event_types == (
        "agent_turn_completed", "context_compacted", "memory_candidate_proposed",
    )
    await module.close()


@pytest.mark.asyncio
async def test_memory_candidate_creation_does_not_require_external_write_policy(tmp_path: Path) -> None:
    service = _CandidateService()
    registry = ToolRegistry()
    registry.register(ProposeMemoryTool(service))
    runtime = ToolRuntime(
        registry.freeze(),
        FleetOpsPolicy("env"),
        _UnusedTargetResolver(),
        MemoryAuditPort(),
        MemoryArtifactStore(),
        FakeRedactor(),
        environment_id="env",
        max_concurrent_tools=1,
        permission_requests=FleetOpsPermissionRequestFactory(
            TreeSitterBashParser(), policy_version="test-policy-v1",
        ),
    )
    access = ProjectAccessContext(
        "actor", "project", "session", "env", str(tmp_path.resolve()), 1,
    )
    context = RunContext.create(
        actor_id="actor",
        spec=make_spec(max_environment="env", tool_names=("propose_memory",)),
        budget=BudgetTracker(BudgetLimits()),
        event_sink=MemoryEventSink(),
        run_id="memory-candidate",
        session_id="session",
        session_revision=1,
        project_access=access,
    )

    outcome = (await runtime.invoke_many((ToolCallIntent(
        "candidate-call",
        "propose_memory",
        json.dumps({
            "kind": "user_preference",
            "title": "Concise replies",
            "content": "The user prefers concise replies.",
            "source_ids": ["session-message:message-1"],
        }),
    ),), context))[0]

    assert outcome.result.status is ToolStatus.SUCCESS
    assert outcome.result.data["status"] == "pending"
    assert len(service.calls) == 1


@pytest.mark.asyncio
async def test_explicit_remember_uses_current_authorized_source_and_emits_candidate(tmp_path: Path) -> None:
    settings = _session_settings(tmp_path)
    llm = _RememberingLLM()
    application = build_fleetops_application(llm, application_settings=settings)
    await application.start()
    try:
        project = await create_project(application, actor_id="fleetops-webui")
        session = await application.sessions.create_session(
            environment_id="demo", actor_id="fleetops-webui", project_id=project.project_id,
        )
        first = await application.sessions.submit_message(
            session_id=session.session_id,
            user_input="Hello.",
            actor_id="fleetops-webui",
            expected_revision=session.revision,
        )
        second = await application.sessions.submit_message(
            session_id=session.session_id,
            user_input="Please remember that I prefer concise replies.",
            actor_id="fleetops-webui",
            expected_revision=first.revision,
        )
        calls = await application.session_store.list_tool_calls(session.session_id)
        snapshot = await application.session_store.export_session_snapshot(session.session_id)
    finally:
        await application.close()

    assert second.response.answer == "I proposed a memory candidate for your confirmation."
    assert llm.source_id is not None
    assert any(
        item.tool_name == "propose_memory" and item.status is ToolCallStatus.SUCCEEDED
        for item in calls
    )
    assert any(
        item["event_type"] == "memory_candidate_proposed"
        for item in snapshot["runtime_events"]
    )
    with sqlite3.connect(settings.app_data_root / "plugins" / "memory" / "memory.sqlite") as connection:
        row = connection.execute(
            "SELECT status FROM memory_candidates"
        ).fetchone()
        source = connection.execute(
            "SELECT citation FROM memory_candidate_sources"
        ).fetchone()
    assert row == ("pending",)
    assert source == (llm.source_id,)
