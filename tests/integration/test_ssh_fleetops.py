from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from fleetops.agent_runtime.run_context import RunSpec
from fleetops.agent_runtime.workflow.types import RunStatus
from fleetops.agents.fleetops.agent import AGENT_ID, AGENT_VERSION
from fleetops.agents.fleetops.prompts import PROMPT_VERSION
from fleetops.agents.fleetops.schemas import FleetOpsRequest, FleetOpsResponseStatus
from fleetops.agents.fleetops.workflow import WORKFLOW_ID, WORKFLOW_VERSION
from fleetops.bootstrap.application import (
    build_fleetops_application,
    new_fleetops_context,
)
from fleetops.config.application import FleetOpsSettings
from fleetops.llm.types import (
    FinishReason,
    LLMResponse,
    LLMToolCall,
    ModelCapabilities,
    TokenUsage,
)
from fleetops.application.services.inventory_service import InventoryService
from fleetops.application.ports.remote_access import RemoteCommand
from fleetops.application.ports.credential_store import CredentialKind
from fleetops.infrastructure.inventory.yaml_repository import YamlInventoryRepository
from fleetops.infrastructure.remote.asyncssh_adapter import AsyncSSHRemoteAccess
from fleetops.infrastructure.credentials.file_store import FileCredentialStore
from fleetops.testing.fake_llm import FakeLLM
from fleetops.application.services.action_plan_service import RemoteActionPlanSubject


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("FLEETOPS_RUN_SSH_INTEGRATION") != "1",
        reason="set FLEETOPS_RUN_SSH_INTEGRATION=1 with the Docker demo running",
    ),
]


async def _demo_credentials(path: Path) -> FileCredentialStore:
    store = FileCredentialStore(path)
    await store.put(
        "demo-ssh-key",
        CredentialKind.PRIVATE_KEY,
        str(Path(".fleetops/demo/keys/id_ed25519").resolve()),
    )
    return store


def response(
    *, text: str | None = None, tool_calls: tuple[LLMToolCall, ...] = ()
) -> LLMResponse:
    return LLMResponse(
        text=text,
        tool_calls=tool_calls,
        usage=TokenUsage(input_tokens=50, output_tokens=20, total_tokens=70),
        finish_reason=(FinishReason.TOOL_CALLS if tool_calls else FinishReason.STOP),
        model="fake-fleetops-model",
        latency_ms=1,
    )


class ScriptedFleetOpsLLM:
    model_id = "fake-fleetops-model"
    capabilities = ModelCapabilities(True, False, False, None)

    def __init__(self) -> None:
        target_ids = ["gateway-01", "app-01", "app-02", "data-01"]
        command_specs = [
            ("os_release", "read operating system release", ["cat", "/etc/os-release"]),
            ("kernel", "read kernel identity", ["uname", "-a"]),
            ("load", "read current load averages", ["cat", "/proc/loadavg"]),
            ("memory", "read memory totals and availability", ["cat", "/proc/meminfo"]),
            ("root_disk", "read root filesystem usage", ["df", "-Pk", "/"]),
            ("uptime", "read uptime", ["cat", "/proc/uptime"]),
        ]
        command_arguments = json.dumps(
            {
                "target_ids": target_ids,
                "commands": [
                    {
                        "command_id": command_id,
                        "purpose": purpose,
                        "target_ids": target_ids,
                        "argv": argv,
                        "timeout_seconds": 10,
                    }
                    for command_id, purpose, argv in command_specs
                ],
            },
            separators=(",", ":"),
        )
        self._responses = iter(
            (
                response(
                    tool_calls=(
                        LLMToolCall(
                            id="environment-1",
                            name="fleetops_get_environment_context",
                            arguments_json="{}",
                        ),
                    )
                ),
                response(
                    tool_calls=(
                        LLMToolCall(
                            id="commands-1",
                            name="linux_execute_readonly_commands",
                            arguments_json=command_arguments,
                        ),
                    )
                ),
                response(
                    text=(
                        "已获取 gateway-01、app-01、app-02 和 data-01 的操作系统、"
                        "内核、负载、内存、根分区及运行时长。"
                    )
                ),
            )
        )
        self.requests = []

    async def generate(self, request):
        self.requests.append(request)
        return next(self._responses)


@pytest.mark.asyncio
async def test_real_four_node_governed_agent_loop(tmp_path):
    credential_path = tmp_path / "credentials.json"
    await _demo_credentials(credential_path)
    settings = FleetOpsSettings(
        inventory_path=Path("infra/demo/inventory/demo.yaml"),
        workspace_root=tmp_path / "workspace",
        session_db_path=tmp_path / "sessions.sqlite3",
        artifact_root=tmp_path / "artifacts",
        credential_store_path=credential_path,
        audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl",
    )
    llm = ScriptedFleetOpsLLM()
    application = build_fleetops_application(llm, application_settings=settings)
    spec = RunSpec(
        agent_id=AGENT_ID,
        agent_version=AGENT_VERSION,
        workflow_id=WORKFLOW_ID,
        workflow_version=WORKFLOW_VERSION,
        environment_id="demo",
        model_id=application.runtime.model_id,
        tool_names=application.runtime.toolset.names,
        prompt_version=PROMPT_VERSION,
        policy_version=application.runtime.policy_version,
    )
    context = new_fleetops_context(
        application, actor_id="fleetops-console", spec=spec, run_id="ssh-e2e"
    )
    try:
        outcome = await application.agent.run(
            FleetOpsRequest(
                    query=(
                        "请实际调查当前 demo 环境中每台受管理容器的基础信息。"
                        "先获取可信环境背景，再生成必要的只读诊断命令执行。"
                    ),
                environment_id="demo",
            ),
            context,
        )
    finally:
        await application.close()

    assert outcome.status is RunStatus.COMPLETED
    assert outcome.state.response is not None
    assert outcome.state.response.status is FleetOpsResponseStatus.ANSWERED
    assert outcome.state.evidence_refs == ()
    assert [item.tool_name for item in outcome.state.capability_observations] == [
        "fleetops_get_environment_context",
        "linux_execute_readonly_commands",
    ]
    assert llm.requests[1].messages[-2].tool_calls[0].name == "fleetops_get_environment_context"
    assert llm.requests[1].messages[-1].tool_call_id == "environment-1"
    assert (
        llm.requests[2].messages[-2].tool_calls[0].name
        == "linux_execute_readonly_commands"
    )
    command_payload = json.loads(llm.requests[2].messages[-1].content)
    assert len(command_payload["data"]["results"]) == 24
    assert {item["target_id"] for item in command_payload["data"]["results"]} == {
        "gateway-01",
        "app-01",
        "app-02",
        "data-01",
    }
    audit_lines = settings.audit_path.read_text(encoding="utf-8").splitlines()
    assert json.loads(audit_lines[-1])["event"] == "run_summary"
    assert settings.trace_path.is_file()


@pytest.mark.asyncio
async def test_demo_write_identity_has_two_bounded_management_mechanisms(tmp_path):
    """Verify OS containment directly; no model-visible write Tool is involved."""

    inventory = InventoryService(
        YamlInventoryRepository(Path("infra/demo/inventory/demo.yaml")).load()
    )
    remote = AsyncSSHRemoteAccess(
        inventory,
        await _demo_credentials(tmp_path / "credentials.json"),
        max_concurrent_hosts=2,
    )
    try:
        identity = await remote.run("app-01", RemoteCommand("identity", ("id", "-u")))
        supervisor = await remote.run(
            "app-01",
            RemoteCommand(
                "supervisor_restart",
                (
                    "supervisorctl",
                    "-c",
                    "/run/fleetops/supervisord.conf",
                    "restart",
                    "order-service",
                ),
            ),
        )
        nginx_reload = await remote.run(
            "gateway-01",
            RemoteCommand(
                "nginx_reload",
                ("sudo", "-n", "/usr/sbin/nginx", "-s", "reload"),
            ),
        )
        forbidden_sudo = await remote.run(
            "gateway-01",
            RemoteCommand("forbidden_sudo", ("sudo", "-n", "/usr/bin/id")),
        )
    finally:
        await remote.close()

    assert identity.stdout.strip() != "0"
    assert supervisor.exit_status == 0
    assert nginx_reload.exit_status == 0
    assert forbidden_sudo.exit_status != 0


@pytest.mark.asyncio
async def test_real_sftp_round_trip_uses_credential_store(tmp_path):
    inventory = InventoryService(
        YamlInventoryRepository(Path("infra/demo/inventory/demo.yaml")).load()
    )
    remote = AsyncSSHRemoteAccess(
        inventory,
        await _demo_credentials(tmp_path / "credentials.json"),
        max_concurrent_hosts=1,
    )
    remote_path = "/tmp/fleetops-phase5-sftp-round-trip.txt"
    content = b"phase5-sftp-round-trip\n"
    try:
        uploaded = await remote.upload(
            "app-01", remote_path, content, overwrite=True
        )
        downloaded = await remote.download("app-01", remote_path)
    finally:
        await remote.run(
            "app-01", RemoteCommand("cleanup_sftp_fixture", ("rm", "-f", remote_path))
        )
        await remote.close()

    assert uploaded.dispatch_status.value == "acknowledged"
    assert uploaded.effect_status.value == "succeeded"
    assert downloaded.content == content
    assert downloaded.sha256 == uploaded.sha256


def controlled_payload(service_id: str) -> dict:
    if service_id == "gateway-service":
        return {
            "goal": "reload gateway-service",
            "summary": "reload the discovered Nginx process",
            "service_id": service_id,
            "target_ids": ["gateway-01"],
            "expected_impact": "configuration reload",
            "batches": [
                {
                    "batch_id": "canary",
                    "target_ids": ["gateway-01"],
                    "write_steps": [
                        {
                            "step_id": "reload-gateway",
                            "target_id": "gateway-01",
                            "command": {
                                "executable": "/usr/sbin/nginx",
                                "argv": ["-s", "reload"],
                                "elevation": "sudo_non_interactive",
                            },
                            "timeout_seconds": 10,
                            "purpose": "reload the discovered gateway manager",
                            "expected_effect": "Nginx reloads configuration",
                        }
                    ],
                    "verification_steps": [
                        {
                            "kind": "command",
                            "step_id": "verify-gateway",
                            "target_id": "gateway-01",
                            "argv": ["pgrep", "-x", "nginx"],
                            "timeout_seconds": 5,
                            "purpose": "verify Nginx remains running",
                            "assertion": {"expected_exit_status": 0},
                        }
                    ],
                }
            ],
        }

    def batch(batch_id: str, target_id: str) -> dict:
        return {
            "batch_id": batch_id,
            "target_ids": [target_id],
            "write_steps": [
                {
                    "step_id": f"restart-{target_id}",
                    "target_id": target_id,
                    "command": {
                        "executable": "/usr/bin/supervisorctl",
                        "argv": [
                            "-c",
                            "/run/fleetops/supervisord.conf",
                            "restart",
                            "order-service",
                        ],
                        "elevation": "none",
                    },
                    "timeout_seconds": 10,
                    "purpose": "restart the discovered Supervisor process",
                    "expected_effect": "order-service restarts",
                }
            ],
            "verification_steps": [
                {
                    "kind": "command",
                    "step_id": f"verify-{target_id}",
                    "target_id": target_id,
                    "argv": ["pgrep", "-f", "/opt/fleetops-demo/app.py"],
                    "timeout_seconds": 5,
                    "purpose": "verify the application process",
                    "assertion": {"expected_exit_status": 0},
                }
            ],
        }

    return {
        "goal": "restart order-service",
        "summary": "restart both Supervisor-managed instances by canary",
        "service_id": service_id,
        "target_ids": ["app-01", "app-02"],
        "expected_impact": "each instance is briefly unavailable",
        "batches": [batch("canary", "app-01"), batch("remaining", "app-02")],
    }


@pytest.mark.parametrize("service_id", ["order-service", "gateway-service"])
@pytest.mark.asyncio
async def test_real_controlled_shell_approval_pipeline(service_id, tmp_path):
    payload = controlled_payload(service_id)
    credential_path = tmp_path / service_id / "credentials.json"
    await _demo_credentials(credential_path)
    settings = FleetOpsSettings(
        inventory_path=Path("infra/demo/inventory/demo.yaml"),
        policy_path=Path("config/policies/demo.yaml"),
        workspace_root=tmp_path / service_id / "workspace",
        session_db_path=tmp_path / service_id / "sessions.sqlite3",
        artifact_root=tmp_path / service_id / "artifacts",
        credential_store_path=credential_path,
        audit_path=tmp_path / service_id / "audit.jsonl",
        trace_path=tmp_path / service_id / "trace.jsonl",
        trace_enabled=False,
    )
    present_plan = LLMToolCall(
        id=f"plan-{service_id}",
        name="fleetops_present_plan",
        arguments_json=json.dumps(
            {
                "goal": payload["goal"],
                "revision": 1,
                "workspace_root": str(settings.workspace_root.resolve()),
                "machine_scope": payload["target_ids"],
                "steps": [
                    {
                        "step_id": f"execute-{service_id}",
                        "title": payload["goal"],
                        "operation_family": "generic",
                        "files": [],
                        "machine_ids": payload["target_ids"],
                        "effect_class": "write",
                        "verification": "run the frozen verification steps",
                        "requires_effect_approval": True,
                    }
                ],
            },
            ensure_ascii=False,
        ),
    )
    controlled_call = LLMToolCall(
        id=f"write-{service_id}",
        name="linux_execute_controlled_commands",
        arguments_json=json.dumps(payload, ensure_ascii=False),
    )
    application = build_fleetops_application(
        FakeLLM(
            (
                response(tool_calls=(present_plan,)),
                response(tool_calls=(controlled_call,)),
                response(text=f"{service_id} completed"),
            ),
            model_id="fake-model",
            capabilities=ModelCapabilities(True, False, False, None),
        ),
        application_settings=settings,
    )
    await application.start()
    try:
        proposed = await application.sessions.start_session(
            query=payload["goal"],
            environment_id="demo",
            actor_id="fleetops-console",
            machine_scope=tuple(payload["target_ids"]),
        )
        assert proposed.response.status is FleetOpsResponseStatus.NEEDS_PLAN_APPROVAL
        task_plan = proposed.response.task_plan
        assert task_plan is not None
        awaiting = await application.sessions.approve_task_plan(
            session_id=proposed.session_id,
            plan_revision=task_plan.revision,
            actor_id="fleetops-console",
            expected_revision=proposed.revision,
        )
        assert awaiting.response.status is FleetOpsResponseStatus.NEEDS_APPROVAL
        request = awaiting.response.approval_request
        assert request is not None
        assert isinstance(request.subject, RemoteActionPlanSubject)
        revision = awaiting.revision
        for step in request.subject.step_approvals:
            update = await application.sessions.decide_action_step(
                session_id=proposed.session_id,
                plan_id=request.plan.plan_id,
                action_plan_hash=request.plan.action_plan_hash,
                step_id=step.step_id,
                approved=True,
                actor_id="fleetops-console",
                expected_revision=revision,
            )
            revision = update.revision
        completed = await application.sessions.approve_action(
            session_id=proposed.session_id,
            plan_id=request.plan.plan_id,
            action_plan_hash=request.plan.action_plan_hash,
            actor_id="fleetops-console",
            expected_revision=revision,
        )
        calls = await application.session_store.list_tool_calls(proposed.session_id)
    finally:
        await application.close()

    assert completed.response.status is FleetOpsResponseStatus.ANSWERED
    write_call = next(
        item for item in calls if item.source_call_id == f"write-{service_id}"
    )
    assert write_call.status.value == "completed"
    assert write_call.artifact_ids
    audit = settings.audit_path.read_text(encoding="utf-8")
    assert request.plan.action_plan_hash in audit
    assert write_call.authorization_id in audit
