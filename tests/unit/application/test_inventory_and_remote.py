from __future__ import annotations

from pathlib import Path
import asyncio
from types import SimpleNamespace

import asyncssh
import pytest
from pydantic import BaseModel

from fleetops.tools.core.types import ToolDefinition, ToolRisk
from fleetops.application.ports.remote_access import (
    ControlledShellCommand,
    DispatchStatus,
    EffectStatus,
    RemoteAccessError,
    RemoteCommand,
)
from fleetops.application.ports.target_resolver import (
    TargetResolutionError,
    TargetResolutionRequest,
)
from fleetops.application.services.inventory_service import (
    InventoryService,
    InventoryTargetResolver,
)
from fleetops.infrastructure.inventory.yaml_repository import YamlInventoryRepository
from fleetops.infrastructure.remote.asyncssh_adapter import AsyncSSHRemoteAccess


INVENTORY_PATH = Path("infra/demo/inventory/demo.yaml")


class TargetInput(BaseModel):
    target_ids: tuple[str, ...]


class EmptyOutput(BaseModel):
    ok: bool


def definition() -> ToolDefinition:
    return ToolDefinition(
        name="linux_test",
        description="test",
        input_model=TargetInput,
        output_model=EmptyOutput,
        read_only=True,
        concurrency_safe=True,
        exclusive=False,
        idempotent=True,
        risk=ToolRisk.LOW,
        timeout_seconds=1,
    )


def test_yaml_inventory_loads_topology_and_resolves_paths():
    inventory = YamlInventoryRepository(INVENTORY_PATH).load()
    service = InventoryService(inventory)
    assert service.host_ids_for_service("order-service") == ("app-01", "app-02")
    assert service.dependency_host_ids("order-service") == ("data-01",)
    assert inventory.ssh.identity_file.is_absolute()
    assert inventory.ssh.known_hosts_file.is_absolute()


@pytest.mark.asyncio
async def test_target_resolver_rejects_unregistered_hosts(make_run_context):
    inventory = InventoryService(YamlInventoryRepository(INVENTORY_PATH).load())
    resolver = InventoryTargetResolver(inventory)
    run = make_run_context(environment_id="demo", tool_names=("linux_test",))
    assert await resolver.resolve(
        TargetResolutionRequest(
            environment_id=run.spec.environment_id,
            validated_input=TargetInput(target_ids=("app-01",)),
        )
    ) == ("app-01",)
    with pytest.raises(TargetResolutionError):
        await resolver.resolve(
            TargetResolutionRequest(
                environment_id=run.spec.environment_id,
                validated_input=TargetInput(target_ids=("10.0.0.1",)),
            )
        )


def test_remote_command_quotes_shell_metacharacters_as_data():
    command = RemoteCommand("safe", ("printf", "%s", "value; touch /tmp/pwned"))
    assert command.render() == "printf %s 'value; touch /tmp/pwned'"


@pytest.mark.asyncio
async def test_asyncssh_adapter_defers_missing_file_check_until_first_use(tmp_path):
    inventory = YamlInventoryRepository(INVENTORY_PATH).load()
    inventory = inventory.model_copy(
        update={
            "ssh": inventory.ssh.model_copy(
                update={
                    "identity_file": tmp_path / "missing-key",
                    "known_hosts_file": tmp_path / "missing-known-hosts",
                }
            )
        }
    )

    adapter = AsyncSSHRemoteAccess(
        InventoryService(inventory), max_concurrent_hosts=1
    )

    with pytest.raises(RemoteAccessError) as caught:
        await adapter.run("app-01", RemoteCommand("status", ("true",)))

    assert caught.value.code == "ssh_configuration_unavailable"
    assert caught.value.retryable is False


@pytest.mark.asyncio
async def test_asyncssh_adapter_forces_known_hosts_and_reuses_connection(tmp_path):
    key = tmp_path / "id"
    known_hosts = tmp_path / "known_hosts"
    key.write_text("key", encoding="utf-8")
    known_hosts.write_text("host", encoding="utf-8")
    inventory = YamlInventoryRepository(INVENTORY_PATH).load()
    inventory = inventory.model_copy(
        update={
            "ssh": inventory.ssh.model_copy(
                update={"identity_file": key, "known_hosts_file": known_hosts}
            )
        }
    )
    calls = []

    class Connection:
        closed = False

        def is_closed(self):
            return self.closed

        async def run(self, command, **kwargs):
            calls.append(("run", command, kwargs))
            return SimpleNamespace(exit_status=0, stdout="ok", stderr="")

        def close(self):
            self.closed = True

        async def wait_closed(self):
            return None

    connection = Connection()

    async def connect(*args, **kwargs):
        calls.append(("connect", args, kwargs))
        return connection

    adapter = AsyncSSHRemoteAccess(
        InventoryService(inventory), max_concurrent_hosts=2, connector=connect
    )
    await adapter.run("app-01", RemoteCommand("status", ("true",)))
    await adapter.run("app-01", RemoteCommand("status", ("true",)))
    connect_calls = [call for call in calls if call[0] == "connect"]
    assert len(connect_calls) == 1
    assert connect_calls[0][2]["known_hosts"] == str(known_hosts)
    assert connect_calls[0][2]["client_keys"] == [str(key)]
    await adapter.close()


@pytest.mark.asyncio
async def test_asyncssh_host_key_mismatch_fails_without_retry(tmp_path):
    key = tmp_path / "id"
    known_hosts = tmp_path / "known_hosts"
    key.write_text("key", encoding="utf-8")
    known_hosts.write_text("host", encoding="utf-8")
    loaded = YamlInventoryRepository(INVENTORY_PATH).load()
    loaded = loaded.model_copy(
        update={
            "ssh": loaded.ssh.model_copy(
                update={"identity_file": key, "known_hosts_file": known_hosts}
            )
        }
    )

    async def reject(*args, **kwargs):
        raise asyncssh.HostKeyNotVerifiable("mismatch details must stay internal")

    adapter = AsyncSSHRemoteAccess(
        InventoryService(loaded), max_concurrent_hosts=1, connector=reject
    )
    with pytest.raises(RemoteAccessError) as caught:
        await adapter.run("app-01", RemoteCommand("status", ("true",)))
    assert caught.value.code == "ssh_host_key_not_verifiable"
    assert caught.value.retryable is False
    assert "mismatch details" not in caught.value.safe_message


@pytest.mark.asyncio
async def test_started_write_timeout_is_unknown_and_never_replayed(tmp_path):
    key = tmp_path / "id"
    known_hosts = tmp_path / "known_hosts"
    key.write_text("key", encoding="utf-8")
    known_hosts.write_text("host", encoding="utf-8")
    loaded = YamlInventoryRepository(INVENTORY_PATH).load()
    loaded = loaded.model_copy(
        update={
            "ssh": loaded.ssh.model_copy(
                update={"identity_file": key, "known_hosts_file": known_hosts}
            )
        }
    )
    calls = 0

    class Connection:
        def is_closed(self):
            return False

        async def run(self, command, **kwargs):
            nonlocal calls
            calls += 1
            raise TimeoutError

        def close(self):
            pass

    async def connect(*args, **kwargs):
        return Connection()

    adapter = AsyncSSHRemoteAccess(
        InventoryService(loaded), max_concurrent_hosts=1, connector=connect
    )
    result = await adapter.run_shell(
        "app-01",
        ControlledShellCommand(
            "restart",
            "supervisorctl restart order-service",
            "bash",
            "/home/fleetops",
        ),
        timeout_seconds=5,
    )

    assert result.dispatch_status is DispatchStatus.UNKNOWN
    assert result.effect_status is EffectStatus.UNKNOWN
    assert result.error_code == "remote_write_timeout_unknown"
    assert calls == 1


@pytest.mark.asyncio
async def test_started_write_cancellation_is_unknown_instead_of_safe_cancelled(tmp_path):
    key = tmp_path / "id"
    known_hosts = tmp_path / "known_hosts"
    key.write_text("key", encoding="utf-8")
    known_hosts.write_text("host", encoding="utf-8")
    loaded = YamlInventoryRepository(INVENTORY_PATH).load()
    loaded = loaded.model_copy(
        update={
            "ssh": loaded.ssh.model_copy(
                update={"identity_file": key, "known_hosts_file": known_hosts}
            )
        }
    )

    class Connection:
        def is_closed(self):
            return False

        async def run(self, command, **kwargs):
            raise asyncio.CancelledError

        def close(self):
            pass

    async def connect(*args, **kwargs):
        return Connection()

    adapter = AsyncSSHRemoteAccess(
        InventoryService(loaded), max_concurrent_hosts=1, connector=connect
    )
    result = await adapter.run_shell(
        "app-01",
        ControlledShellCommand(
            "restart", "supervisorctl restart order-service", "bash", "/home/fleetops"
        ),
        timeout_seconds=5,
    )

    assert result.dispatch_status is DispatchStatus.UNKNOWN
    assert result.effect_status is EffectStatus.UNKNOWN
    assert result.error_code == "remote_write_cancelled_unknown"
