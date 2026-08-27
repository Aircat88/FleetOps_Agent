from pathlib import Path
import json
import asyncio

import pytest
from llama_index.core.embeddings import MockEmbedding

from fleetops.agent_runtime.run_context import RunSpec
from fleetops.agent_runtime.budgets import BudgetLimits, BudgetTracker
from fleetops.agent_runtime.run_context import RunContext
from fleetops.agent_runtime.runtime import AgentRuntime
from fleetops.agents.fleetops.agent import AGENT_ID, AGENT_VERSION, FleetOpsAgent
from fleetops.agents.fleetops.context import FleetOpsContextAssembler
from fleetops.agents.fleetops.prompts import PROMPT_VERSION
from fleetops.agents.fleetops.schemas import FleetOpsRequest, FleetOpsResponseStatus
from fleetops.agents.fleetops.workflow import WORKFLOW_ID, WORKFLOW_VERSION
from fleetops.application.ports.local_execution import LocalExecutionSettingsSnapshot
from fleetops.application.services.inventory_service import InventoryService, InventoryTargetResolver
from fleetops.application.services.local_process_service import LocalExecutionService
from fleetops.config.context import ContextSettings
from fleetops.config.application import FleetOpsSettings
from fleetops.bootstrap.application import build_fleetops_application
from fleetops.infrastructure.inventory.yaml_repository import YamlInventoryRepository
from fleetops.infrastructure.attachments.service import AttachmentService
from fleetops.infrastructure.knowledge.source_adapter import ManagedKnowledgeSource
from fleetops.infrastructure.session.sqlite import SQLiteSessionStore
from fleetops.llm.types import FinishReason, LLMResponse, LLMToolCall, ModelCapabilities, TokenUsage
from fleetops.testing.fake_llm import FakeLLM
from fleetops.testing.fake_ports import (
    FakeRedactor,
    MemoryArtifactStore,
    MemoryAuditPort,
    StaticPolicy,
)
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.loader import ToolLoader
from fleetops.infrastructure.local.process_executor import WindowsLocalProcessDriver
from fleetops.tools.core.runtime import ToolRuntime
from fleetops.application.services.permission_service import FleetOpsPermissionRequestFactory
from fleetops.domain.knowledge import KnowledgeHit, KnowledgeReadResult
from fleetops.domain.project import ProjectAccessContext
from fleetops.infrastructure.shell.tree_sitter_bash import TreeSitterBashParser
from fleetops.infrastructure.shell.powershell_ast import PowerShellAstParser
from fleetops.plugins.knowledge.tools import ReadKnowledgeTool, SearchKnowledgeTool
from fleetops.plugins.knowledge.module import KnowledgePluginConfig, KnowledgePluginModule
from fleetops.config.application import KnowledgeEmbeddingSettings
from fleetops.testing.fake_event_sink import MemoryEventSink
from tests.conftest import make_context
from tests.fixtures.projects import create_project


class RecordingRemote:
    def __init__(self):
        self.calls = []


def response(*, text=None, calls=()):
    if text is not None and not calls:
        calls = (LLMToolCall(
            id=f"completion-{abs(hash(text))}",
            name="fleetops_submit_completion",
            arguments_json=json.dumps({"outcome": "success", "answer": text}),
        ),)
    return LLMResponse(
        text=text,
        tool_calls=tuple(calls),
        usage=TokenUsage(input_tokens=5, output_tokens=5, total_tokens=10),
        finish_reason=FinishReason.TOOL_CALLS if calls else FinishReason.STOP,
        model="fake-model",
        latency_ms=1,
    )


def build_agent(responses, *, plugin_tools=()):
    local_settings = LocalExecutionSettingsSnapshot(
        observe_window_ms=100,
        global_timeout_ms=5_000,
        pending_output_limit_chars=256_000,
        tail_output_limit_chars=1_000_000,
        doom_loop_threshold=8,
        termination_grace_ms=3_000,
    )
    source = InventoryService(
        YamlInventoryRepository(Path("infra/demo/inventory/demo.yaml")).load()
    )
    remote = RecordingRemote()
    audit = MemoryAuditPort()
    built_in_tool_names = (
        "fleetops_request_user_input",
        "fleetops_get_environment_context",
        "calculator_calculate_expression",
    )
    tool_names = built_in_tool_names + tuple(tool.name for _, tool in plugin_tools)
    registry = ToolLoader().load(
        built_in_tool_names,
        ToolDependencies(
            inventory=source,
            remote_access=remote,  # type: ignore[arg-type]
            local_execution=LocalExecutionService(
                WindowsLocalProcessDriver(settings=local_settings),
                local_settings,
                audit,
            ),
        ),
        plugin_tools=plugin_tools,
    )
    llm = FakeLLM(
        responses,
        capabilities=ModelCapabilities(True, False, False, 128_000),
    )
    policy = StaticPolicy()
    tools = ToolRuntime(
        registry,
        policy,
        InventoryTargetResolver(source),
        audit,
        MemoryArtifactStore(),
        FakeRedactor(),
        environment_id="demo",
        max_concurrent_tools=4,
        permission_requests=FleetOpsPermissionRequestFactory(
            TreeSitterBashParser(),
            policy_version=policy.version,
            local_command_parser=PowerShellAstParser(),
            local_execution_settings=local_settings,
        ),
    )
    agent = FleetOpsAgent.create(
        runtime=AgentRuntime(None, llm),
        tools=tools,
        tool_names=tool_names,
        tool_registry=registry,
        assembler=FleetOpsContextAssembler(ContextSettings()),
    )
    spec = RunSpec(
        agent_id=AGENT_ID,
        agent_version=AGENT_VERSION,
        workflow_id=WORKFLOW_ID,
        workflow_version=WORKFLOW_VERSION,
        environment_id="demo",
        model_id="fake-model",
        tool_snapshot=registry.snapshot().contracts,
        prompt_version=PROMPT_VERSION,
        policy_version="test-policy-v1",
    )
    return agent, llm, remote, spec


class KnowledgeService:
    async def search(self, _access, _query, *, limit):
        assert limit == 5
        return (
            KnowledgeHit(
                citation_id="kc_e2e_citation_123456", citation="[知识库：部署手册 v1 · 第 3 页]",
                title="部署手册", version=1, location="第 3 页", snippet="发布前必须完成回滚检查。",
                match_reasons=("keyword",), score=1.0,
            ),
        ), False

    async def read(self, _access, citation_id):
        assert citation_id == "kc_e2e_citation_123456"
        return KnowledgeReadResult(
            citation="[知识库：部署手册 v1 · 第 3 页]", title="部署手册", version=1,
            location="第 3 页", content="发布前必须完成回滚检查。", source_media_type="text/markdown",
        )


@pytest.mark.asyncio
async def test_knowledge_plugin_search_read_and_cited_answer_loop(tmp_path):
    service = KnowledgeService()
    agent, llm, remote, spec = build_agent(
        [
            response(calls=(LLMToolCall(
                id="knowledge-search", name="search_knowledge",
                arguments_json=json.dumps({"query": "发布前需要检查什么？"}, ensure_ascii=False),
            ),)),
            response(calls=(LLMToolCall(
                id="knowledge-read", name="read_knowledge",
                arguments_json=json.dumps({"citation_id": "kc_e2e_citation_123456"}),
            ),)),
            response(text="发布前必须完成回滚检查。[知识库：部署手册 v1 · 第 3 页]"),
        ],
        plugin_tools=(("knowledge", SearchKnowledgeTool(service)), ("knowledge", ReadKnowledgeTool(service))),
    )
    project_access = ProjectAccessContext("actor-1", "project-a", "session-a", "demo", str(tmp_path), 1)
    run = RunContext.create(
        actor_id="actor-1", spec=spec, budget=BudgetTracker(BudgetLimits()), event_sink=MemoryEventSink(),
        run_id="e2e-knowledge", session_id="session-a", session_revision=1, project_access=project_access,
    )
    outcome = await agent.run(FleetOpsRequest(query="根据资料说明发布前检查项。", environment_id="demo"), run)

    assert [message.tool_call_id for message in outcome.state.messages if message.role.value == "tool"] == ["knowledge-search", "knowledge-read"]
    assert json.loads(outcome.state.messages[2].content)["data"]["results"][0]["citation_id"] == "kc_e2e_citation_123456"
    assert outcome.state.response.answer == "发布前必须完成回滚检查。[知识库：部署手册 v1 · 第 3 页]"
    assert {item.name for item in llm.requests[0].tools} >= {"search_knowledge", "read_knowledge"}
    assert remote.calls == []


class _Upload:
    def __init__(self, content: bytes) -> None:
        self._content = content

    async def read(self, size: int) -> bytes:
        del size
        content, self._content = self._content, b""
        return content


@pytest.mark.asyncio
async def test_real_knowledge_plugin_import_attachment_and_cited_answer_loop(tmp_path):
    store = SQLiteSessionStore(tmp_path / "sessions.sqlite3")
    await store.initialize()
    attachments = AttachmentService(tmp_path / "attachments", store)
    module = KnowledgePluginModule(
        KnowledgePluginConfig(), tmp_path / "plugins" / "knowledge",
        source=ManagedKnowledgeSource(attachments, tmp_path / "plugins" / "knowledge"),
        embedding_settings=KnowledgeEmbeddingSettings(_env_file=None), audit=MemoryAuditPort(),
    )
    module._semantic._embedding = MockEmbedding(embed_dim=1536)
    await module.initialize()
    try:
        attachment = await attachments.stage_upload(
            _Upload("# 发布\n## 回滚\n发布前必须完成回滚检查。".encode()),
            actor_id="actor-1", draft_id="knowledge-e2e", source="browser_dev",
            declared_media_type="text/markdown", filename="release.md", idempotency_key="knowledge-e2e-upload",
        )
        project_access = ProjectAccessContext("actor-1", "project-a", "session-a", "demo", str(tmp_path), 1)
        job = (await module.service.create_imports(
            project_access, attachment_ids=(attachment.attachment_id,), idempotency_key="knowledge-e2e-import",
        ))[0]
        for _ in range(100):
            current = await module.service.import_job(project_access, job.job_id)
            if current is not None and current.status.value in {"ready", "degraded", "failed"}:
                break
            await asyncio.sleep(0.02)
        assert current is not None and current.status.value == "ready"

        hits, semantic_unavailable = await module.service.search(project_access, "回滚检查")
        assert semantic_unavailable is False
        assert len(hits) == 1
        assert hits[0].citation == "[知识库：release.md v1 · 发布 / 回滚]"
        agent, llm, remote, spec = build_agent(
            [
                response(calls=(LLMToolCall(
                    id="knowledge-search", name="search_knowledge",
                    arguments_json=json.dumps({"query": "回滚检查"}, ensure_ascii=False),
                ),)),
                response(calls=(LLMToolCall(
                    id="knowledge-read", name="read_knowledge",
                    arguments_json=json.dumps({"citation_id": hits[0].citation_id}),
                ),)),
                response(text="发布前必须完成回滚检查。[知识库：release.md v1 · 发布 / 回滚]"),
            ],
            plugin_tools=(("knowledge", SearchKnowledgeTool(module.service)), ("knowledge", ReadKnowledgeTool(module.service))),
        )
        run = RunContext.create(
            actor_id="actor-1", spec=spec, budget=BudgetTracker(BudgetLimits()), event_sink=MemoryEventSink(),
            run_id="e2e-real-knowledge", session_id="session-a", session_revision=1, project_access=project_access,
        )
        outcome = await agent.run(FleetOpsRequest(query="根据资料说明发布前检查项。", environment_id="demo"), run)

        assert outcome.state.response.answer == "发布前必须完成回滚检查。[知识库：release.md v1 · 发布 / 回滚]"
        assert {item.name for item in llm.requests[0].tools} >= {"search_knowledge", "read_knowledge"}
        assert remote.calls == []
    finally:
        await module.close()


@pytest.mark.asyncio
async def test_calculator_tool_call_result_and_answer_form_complete_history_loop():
    agent, llm, remote, spec = build_agent(
        [
            response(
                calls=(
                    LLMToolCall(
                        id="calculate",
                        name="calculator_calculate_expression",
                        arguments_json=json.dumps({"expression": "2 + 3 * 4"}),
                    ),
                )
            ),
            response(text="使用计算器计算的结果是 14。"),
        ]
    )
    run, _ = make_context(spec=spec, run_id="e2e-calculator")
    outcome = await agent.run(
        FleetOpsRequest(
            query="使用计算器为我计算 2 + 3 * 4。",
            environment_id="demo",
        ),
        run,
    )

    assert [message.role.value for message in outcome.state.messages] == [
        "user",
        "assistant",
        "tool",
        "assistant",
    ]
    assert outcome.state.messages[1].tool_calls[0].name == (
        "calculator_calculate_expression"
    )
    tool_payload = json.loads(outcome.state.messages[2].content)
    assert tool_payload["status"] == "success"
    assert tool_payload["data"]["result"] == "14"
    assert {
        item.name for item in llm.requests[0].tools
    } >= {"calculator_calculate_expression"}
    assert llm.requests[1].messages[-1].role.value == "tool"
    assert json.loads(llm.requests[1].messages[-1].content)["data"]["result"] == "14"
    assert outcome.state.response.status is FleetOpsResponseStatus.ANSWERED
    assert outcome.state.response.answer == "使用计算器计算的结果是 14。"
    assert remote.calls == []


@pytest.mark.asyncio
async def test_multiple_expressions_use_one_llm_response_and_many_atomic_tool_calls():
    expressions = (
        "2 + 3 * 4",
        "(2 + 3) * 4",
        "2 ^ 8",
        "2 ** 8",
        "sqrt(81)",
        "√(16)",
        "-5 + 2",
    )
    expected = ("14", "20", "256", "256", "9", "4", "-3")
    calls = tuple(
        LLMToolCall(
            id=f"calculate-{index}",
            name="calculator_calculate_expression",
            arguments_json=json.dumps({"expression": expression}, ensure_ascii=False),
        )
        for index, expression in enumerate(expressions, start=1)
    )
    agent, llm, remote, spec = build_agent(
        [
            response(calls=calls),
            response(text="各表达式结果依次为：14、20、256、256、9、4、-3。"),
        ]
    )
    run, _ = make_context(spec=spec, run_id="e2e-calculator-many")
    outcome = await agent.run(
        FleetOpsRequest(
            query="使用计算器计算下面每一个表达式。",
            environment_id="demo",
        ),
        run,
    )

    assert len(llm.requests) == 2
    assert outcome.state.messages[1].tool_calls == calls
    assert [message.role.value for message in outcome.state.messages] == [
        "user",
        "assistant",
        "tool",
        "tool",
        "tool",
        "tool",
        "tool",
        "tool",
        "tool",
        "assistant",
    ]
    tool_messages = outcome.state.messages[2:-1]
    assert tuple(
        json.loads(message.content)["data"]["result"] for message in tool_messages
    ) == expected
    assert tuple(message.tool_call_id for message in tool_messages) == tuple(
        call.id for call in calls
    )
    assert llm.requests[1].messages[-7:] == tool_messages
    assert outcome.state.response.answer == (
        "各表达式结果依次为：14、20、256、256、9、4、-3。"
    )
    assert remote.calls == []

@pytest.mark.asyncio
async def test_request_user_input_pauses_and_resumes_through_persisted_interaction(tmp_path):
    llm = FakeLLM(
        [
            response(calls=(LLMToolCall(
                id="ask", name="fleetops_request_user_input",
                arguments_json=json.dumps({
                    "question": "Which service?",
                    "missing_fields": ["service_id"],
                }),
            ),)),
            response(text="Thanks, I can continue now."),
        ],
        capabilities=ModelCapabilities(True, False, False, 128_000),
    )
    settings = FleetOpsSettings(
        workspace_root=tmp_path / "workspace",
        session_db_path=tmp_path / "sessions.sqlite3",
        artifact_root=tmp_path / "artifacts",
        credential_store_path=tmp_path / "credentials.json",
        audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl",
        trace_enabled=False,
        _env_file=None,
    )
    application = build_fleetops_application(llm, application_settings=settings)
    await application.start()
    try:
        project = await create_project(application, actor_id="operator")
        first = await application.sessions.start_session(
            query="inspect it", environment_id="demo", actor_id="operator",
            project_id=project.project_id,
        )
        request = first.response.interaction_request
        assert first.response.status is FleetOpsResponseStatus.NEEDS_USER_INPUT
        assert request is not None
        second = await application.sessions.reply_interaction(
            session_id=first.session_id,
            interaction_id=request.interaction_id,
            interaction_revision=request.record_revision,
            response={"service_id": "order-service"},
            prepared_action_hash=None,
            actor_id="operator",
            expected_revision=first.revision,
        )
    finally:
        await application.close()
    assert second.response.status is FleetOpsResponseStatus.ANSWERED
