from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from fleetops.application.ports.remote_access import (
    RemoteAccessError,
    RemoteCommandResult,
)
from fleetops.application.services.inventory_service import InventoryService
from fleetops.capabilities.builtin.linux.capability import linux_registrations
from fleetops.capabilities.builtin.linux.command_catalog import systemd_status
from fleetops.capabilities.builtin.linux.schemas import ServiceInput
from fleetops.domain.inventory import Inventory
from fleetops.infrastructure.inventory.yaml_repository import YamlInventoryRepository


class FakeRemote:
    def __init__(self, responses):
        self.responses = responses

    async def run(self, host_id, command, *, timeout_seconds=None):
        value = self.responses[(host_id, command.command_id)]
        if isinstance(value, Exception):
            raise value
        return RemoteCommandResult(host_id, command.command_id, *value, 1)


def inventory() -> InventoryService:
    return InventoryService(
        YamlInventoryRepository(Path("infra/demo/inventory/demo.yaml")).load()
    )


def test_linux_base_registers_exactly_seven_read_only_typed_tools():
    registrations = linux_registrations(FakeRemote({}), inventory())
    assert len(registrations) == 7
    assert len({item.definition.name for item in registrations}) == 7
    assert all(item.definition.read_only for item in registrations)
    assert all(item.definition.concurrency_safe for item in registrations)


def test_systemd_renderer_rejects_injection_and_uses_argument_separator():
    command = systemd_status("nginx.service")
    assert command.argv[-2:] == ("--", "nginx.service")
    with pytest.raises(ValueError):
        systemd_status("nginx.service; reboot")


@pytest.mark.asyncio
async def test_service_status_preserves_partial_target_results():
    remote = FakeRemote(
        {
            ("app-01", "linux.process_status"): (0, "10 python app.py\n", ""),
            ("app-02", "linux.process_status"): RemoteAccessError(
                "ssh_failed", "SSH failed", retryable=True
            ),
        }
    )
    registration = next(
        item
        for item in linux_registrations(remote, inventory())
        if item.definition.name == "linux.service_status"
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
