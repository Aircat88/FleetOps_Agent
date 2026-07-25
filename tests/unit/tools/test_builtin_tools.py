from pathlib import Path

import pytest
from pydantic import ValidationError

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
    ToolDirective,
    ToolExecutionContext,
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
async def test_request_user_input_returns_trusted_await_directive():
    tool = RequestUserInputTool()
    outcome = await tool.execute(
        RequestUserInputInput(question="Which host?", missing_fields=("host",)),
        execution(),
    )
    assert tool.get_definition().target_kind is ToolTargetKind.NONE
    assert outcome.directive is ToolDirective.AWAIT_USER_INPUT
    assert outcome.directive_payload.question == "Which host?"


@pytest.mark.asyncio
async def test_environment_context_combines_inventory_without_ssh_secrets():
    source = inventory()
    outcome = await GetEnvironmentContextTool(source).execute(
        EnvironmentContextInput(), execution()
    )
    data = outcome.output.data
    assert data["environment"]["id"] == "demo"
    assert len(data["hosts"]) == len(source.inventory.hosts)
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
    assert outcome.output.data["results"][0]["stdout"] == "ok:gateway-01"
    assert outcome.output.raw_output is not None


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
def test_dynamic_command_schema_rejects_dangerous_argv(argv):
    with pytest.raises(ValidationError) as exc_info:
        ExecuteReadOnlyCommandsInput.model_validate(command_payload(argv))
    assert any(error["type"] == "policy_denied" for error in exc_info.value.errors())


def test_command_plan_requires_exact_unique_target_and_command_sets():
    payload = command_payload()
    payload["target_ids"] = ["gateway-01", "order-01"]
    with pytest.raises(ValidationError):
        ExecuteReadOnlyCommandsInput.model_validate(payload)
