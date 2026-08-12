from pathlib import Path

import pytest

from fleetops.application.ports.remote_access import RemoteCommandResult
from fleetops.application.services.inventory_service import InventoryService
from fleetops.infrastructure.inventory.yaml_repository import YamlInventoryRepository
from fleetops.tools.builtin.fleetops_get_environment_context import (
    EnvironmentContextInput,
    GetEnvironmentContextTool,
)
from fleetops.tools.builtin.fleetops_request_user_input import (
    RequestUserInputInput,
    RequestUserInputTool,
)
from fleetops.tools.builtin.linux_execute_readonly_commands import (
    ExecuteReadOnlyCommandsInput,
    ExecuteReadOnlyCommandsTool,
)
from fleetops.tools.core.types import (
    ToolExecutionContext,
    ToolPrepareContext,
    ToolTargetKind,
)


class RecordingRemote:
    def __init__(self) -> None:
        self.calls = []

    async def run(self, host_id, command, *, timeout_seconds=None):
        self.calls.append((host_id, command, timeout_seconds))
        return RemoteCommandResult(
            host_id=host_id,
            command_id=command.command_id,
            exit_status=0,
            stdout=f"ok:{host_id}",
            stderr="",
            duration_ms=3,
        )


def inventory() -> InventoryService:
    return InventoryService(
        YamlInventoryRepository(Path("infra/demo/inventory/demo.yaml")).load()
    )


def execution(target_ids=()):
    return ToolExecutionContext("run", "actor", "demo", tuple(target_ids), 1)


@pytest.mark.asyncio
async def test_request_user_input_prepare_returns_typed_interaction_intent():
    tool = RequestUserInputTool()
    outcome = await tool.prepare(
        RequestUserInputInput(question="Which host?", missing_fields=("host",)),
        ToolPrepareContext(
            actor_id="actor", session_id="session", root_user_message_id="root",
            source_run_id="run", source_call_id="call", environment_id="demo",
            workspace_root=None,
        ),
    )
    assert tool.get_definition().target_kind is ToolTargetKind.NONE
    assert outcome.kind == "user_input"
    assert outcome.prompt == "Which host?"


@pytest.mark.asyncio
async def test_environment_context_combines_inventory_without_ssh_secrets():
    source = inventory()
    outcome = await GetEnvironmentContextTool(source).execute(
        EnvironmentContextInput(), execution()
    )
    data = outcome.data
    assert data["environment"]["id"] == "demo"
    assert len(data["hosts"]) == len(source.inventory.machines)
    assert len(data["services"]) == len(source.inventory.services)
    serialized = str(data).lower()
    assert "username" not in serialized
    assert "identity_file" not in serialized
    assert "known_hosts_file" not in serialized


def command_payload(argv=("uname", "-a")):
    return {
        "target_ids": ["gateway-01"],
        "commands": [
            {
                "command_id": "host_info",
                "purpose": "read host information",
                "target_ids": ["gateway-01"],
                "argv": list(argv),
                "timeout_seconds": 5,
            }
        ],
    }


@pytest.mark.asyncio
async def test_dynamic_command_executes_structured_argv_and_returns_evidence_data():
    remote = RecordingRemote()
    tool = ExecuteReadOnlyCommandsTool(remote)
    request = ExecuteReadOnlyCommandsInput.model_validate(command_payload())
    outcome = await tool.execute(request, execution(("gateway-01",)))

    assert remote.calls[0][0] == "gateway-01"
    assert remote.calls[0][1].argv == ("uname", "-a")
    assert outcome.data["results"][0]["stdout"] == "ok:gateway-01"
    assert outcome.raw_output is not None


@pytest.mark.parametrize(
    "argv",
    [
        ("rm", "-rf", "/tmp/x"),
        ("bash", "-c", "id"),
        ("cat", "/root/.ssh/id_rsa"),
        ("find", "/tmp", "-delete"),
        ("sysctl", "-w", "x=y"),
        ("ip", "link", "set", "eth0", "down"),
        ("cat", "/etc/hosts", "|", "tee", "/tmp/x"),
    ],
)
def test_dynamic_command_schema_only_validates_shape_not_command_policy(argv):
    request = ExecuteReadOnlyCommandsInput.model_validate(command_payload(argv))
    assert request.commands[0].argv == argv


def test_command_plan_requires_exact_unique_target_and_command_sets():
    payload = command_payload()
    payload["target_ids"] = ["gateway-01", "order-01"]
    with pytest.raises(ValueError):
        ExecuteReadOnlyCommandsInput.model_validate(payload)
