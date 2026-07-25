from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from pydantic import ValidationError

from fleetops.application.ports.remote_access import (
    RemoteAccessError,
    RemoteCommandResult,
)
from fleetops.application.services.inventory_service import InventoryService
from fleetops.capabilities.builtin.linux.capability import linux_registrations
from fleetops.capabilities.builtin.linux.command_catalog import systemd_status
from fleetops.capabilities.builtin.linux.schemas import (
    ExecuteReadOnlyCommandsInput,
    ReadOnlyCommandSpec,
    ServiceInput,
)
from fleetops.domain.inventory import Inventory
from fleetops.infrastructure.inventory.yaml_repository import YamlInventoryRepository


class FakeRemote:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    async def run(self, host_id, command, *, timeout_seconds=None):
        self.calls.append((host_id, command, timeout_seconds))
        value = self.responses[(host_id, command.command_id)]
        if isinstance(value, Exception):
            raise value
        return RemoteCommandResult(host_id, command.command_id, *value, 1)


def inventory() -> InventoryService:
    return InventoryService(
        YamlInventoryRepository(Path("infra/demo/inventory/demo.yaml")).load()
    )


def test_linux_base_registers_dynamic_command_and_seven_typed_tools():
    registrations = linux_registrations(FakeRemote({}), inventory())
    assert len(registrations) == 8
    assert len({item.definition.name for item in registrations}) == 8
    assert all(item.definition.read_only for item in registrations)
    assert all(item.definition.concurrency_safe for item in registrations)


def test_systemd_renderer_rejects_injection_and_uses_argument_separator():
    command = systemd_status("nginx.service")
    assert command.argv[-2:] == ("--", "nginx.service")
    with pytest.raises(ValueError):
        systemd_status("nginx.service; reboot")


@pytest.mark.parametrize(
    "argv",
    [
        ("rm", "-rf", "/tmp/example"),
        ("bash", "-c", "uname -a"),
        ("curl", "https://example.com"),
        ("cat", "/etc/shadow"),
        ("printf", "ok", ">", "/tmp/result"),
    ],
)
def test_dynamic_command_schema_rejects_high_risk_or_shell_argv(argv):
    with pytest.raises(ValidationError):
        ReadOnlyCommandSpec(
            command_id="unsafe_probe",
            purpose="should be rejected",
            target_ids=("app-01",),
            argv=argv,
        )


def test_dynamic_command_plan_requires_unique_ids_and_exact_target_union():
    command = ReadOnlyCommandSpec(
        command_id="kernel",
        purpose="read kernel identity",
        target_ids=("app-01",),
        argv=("uname", "-a"),
    )
    with pytest.raises(ValidationError):
        ExecuteReadOnlyCommandsInput(
            target_ids=("app-01", "app-02"),
            commands=(command,),
        )
    with pytest.raises(ValidationError):
        ExecuteReadOnlyCommandsInput(
            target_ids=("app-01",),
            commands=(command, command),
        )


@pytest.mark.asyncio
async def test_dynamic_command_tool_executes_different_argv_per_target():
    remote = FakeRemote(
        {
            ("app-01", "linux_generated_kernel"): (0, "Linux app-01\n", ""),
            ("data-01", "linux_generated_uptime"): (0, "120.00 60.00\n", ""),
        }
    )
    registration = next(
        item
        for item in linux_registrations(remote, inventory())
        if item.definition.name == "linux_execute_readonly_commands"
    )
    request = ExecuteReadOnlyCommandsInput(
        target_ids=("app-01", "data-01"),
        commands=(
            ReadOnlyCommandSpec(
                command_id="kernel",
                purpose="read kernel identity",
                target_ids=("app-01",),
                argv=("uname", "-a"),
            ),
            ReadOnlyCommandSpec(
                command_id="uptime",
                purpose="read uptime",
                target_ids=("data-01",),
                argv=("cat", "/proc/uptime"),
            ),
        ),
    )

    output = await registration.handler(request, type("Execution", (), {})())

    assert [(call[0], call[1].argv) for call in remote.calls] == [
        ("app-01", ("uname", "-a")),
        ("data-01", ("cat", "/proc/uptime")),
    ]
    assert output.data["results"] == [
        {
            "target_id": "app-01",
            "command_id": "kernel",
            "purpose": "read kernel identity",
            "argv": ["uname", "-a"],
            "status": "completed",
            "exit_status": 0,
            "stdout": "Linux app-01\n",
            "stderr": "",
            "duration_ms": 1,
            "error_code": None,
            "stdout_truncated": False,
            "stderr_truncated": False,
        },
        {
            "target_id": "data-01",
            "command_id": "uptime",
            "purpose": "read uptime",
            "argv": ["cat", "/proc/uptime"],
            "status": "completed",
            "exit_status": 0,
            "stdout": "120.00 60.00\n",
            "stderr": "",
            "duration_ms": 1,
            "error_code": None,
            "stdout_truncated": False,
            "stderr_truncated": False,
        },
    ]
    assert [item.status.value for item in output.target_results] == [
        "success",
        "success",
    ]


@pytest.mark.asyncio
async def test_dynamic_command_transport_failure_is_returned_as_partial():
    remote = FakeRemote(
        {
            ("app-01", "linux_generated_kernel"): (0, "Linux app-01\n", ""),
            ("app-01", "linux_generated_uptime"): RemoteAccessError(
                "remote_timeout", "timed out", retryable=True
            ),
        }
    )
    registration = next(
        item
        for item in linux_registrations(remote, inventory())
        if item.definition.name == "linux_execute_readonly_commands"
    )
    request = ExecuteReadOnlyCommandsInput(
        target_ids=("app-01",),
        commands=(
            ReadOnlyCommandSpec(
                command_id="kernel",
                purpose="read kernel identity",
                target_ids=("app-01",),
                argv=("uname", "-a"),
            ),
            ReadOnlyCommandSpec(
                command_id="uptime",
                purpose="read uptime",
                target_ids=("app-01",),
                argv=("cat", "/proc/uptime"),
            ),
        ),
    )

    output = await registration.handler(request, type("Execution", (), {})())

    assert [item["status"] for item in output.data["results"]] == [
        "completed",
        "failed",
    ]
    assert output.data["results"][1]["error_code"] == "remote_timeout"
    assert output.target_results[0].status.value == "partial"


@pytest.mark.asyncio
async def test_service_status_preserves_partial_target_results():
    remote = FakeRemote(
        {
            ("app-01", "linux_process_status"): (0, "10 python app.py\n", ""),
            ("app-02", "linux_process_status"): RemoteAccessError(
                "ssh_failed", "SSH failed", retryable=True
            ),
        }
    )
    registration = next(
        item
        for item in linux_registrations(remote, inventory())
        if item.definition.name == "linux_service_status"
    )
    output = await registration.handler(
        ServiceInput(
            target_ids=("app-01", "app-02"), service_id="order-service"
        ),
        type("Execution", (), {})(),
    )
    assert [item.status.value for item in output.target_results] == [
        "success",
        "failed",
    ]
    assert output.data["results"][0]["running"] is True
