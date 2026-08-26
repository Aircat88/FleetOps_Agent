from __future__ import annotations

import asyncio
import pickle
from pathlib import Path
from types import SimpleNamespace

import asyncssh
import pytest
from pydantic import BaseModel

from fleetops.application.ports.credential_store import CredentialKind, ResolvedCredential
from fleetops.application.ports.remote_access import (
    ControlledShellCommand, DispatchStatus, EffectStatus, RemoteAccessError,
    RemoteCommand,
)
from fleetops.application.ports.target_resolver import TargetResolutionError, TargetResolutionRequest
from fleetops.application.services.inventory_service import InventoryService, InventoryTargetResolver
from fleetops.infrastructure.inventory.yaml_repository import YamlInventoryRepository
from fleetops.infrastructure.remote.asyncssh_adapter import AsyncSSHRemoteAccess


INVENTORY_PATH = Path("infra/demo/inventory/demo.yaml")


class TargetInput(BaseModel):
    target_ids: tuple[str, ...]


class Credentials:
    def __init__(self, value: ResolvedCredential | None = None) -> None:
        self.value = value or ResolvedCredential(CredentialKind.PASSWORD, "demo-password")
        self.references = []

    async def resolve(self, reference):
        self.references.append(reference)
        return self.value


def inventory() -> InventoryService:
    return InventoryService(YamlInventoryRepository(INVENTORY_PATH).load())


def test_yaml_inventory_loads_per_machine_non_secret_configuration():
    source = inventory()
    assert source.host_ids_for_service("order-service") == ("app-01", "app-02")
    assert source.dependency_host_ids("order-service") == ("data-01",)
    spec = source.connection_spec("app-01")
    assert spec.username == "fleetops"
    assert spec.credential_ref.ref == "demo-ssh-key"
    assert source.safe_machine_summaries()[0]["server_identity_verified"] is False


def test_resolved_credentials_are_redacted_and_not_serializable():
    value = ResolvedCredential(CredentialKind.PASSWORD, "secret-value")
    assert "secret-value" not in repr(value)
    with pytest.raises(TypeError):
        pickle.dumps(value)


@pytest.mark.asyncio
async def test_target_resolver_rejects_unregistered_hosts(make_run_context):
    resolver = InventoryTargetResolver(inventory())
    run = make_run_context(environment_id="demo", tool_names=("linux_test",))
    assert await resolver.resolve(TargetResolutionRequest(
        environment_id=run.spec.environment_id,
        validated_input=TargetInput(target_ids=("app-01",)),
    )) == ("app-01",)
    with pytest.raises(TargetResolutionError):
        await resolver.resolve(TargetResolutionRequest(
            environment_id=run.spec.environment_id,
            validated_input=TargetInput(target_ids=("10.0.0.1",)),
        ))


def test_remote_command_quotes_shell_metacharacters_as_data():
    command = RemoteCommand("safe", ("printf", "%s", "value; touch /tmp/pwned"))
    assert command.render() == "printf %s 'value; touch /tmp/pwned'"


@pytest.mark.asyncio
async def test_asyncssh_adapter_resolves_password_per_machine_and_reuses_connection():
    calls = []

    class Connection:
        closed = False
        def is_closed(self): return self.closed
        async def run(self, command, **kwargs):
            calls.append(("run", command, kwargs))
            return SimpleNamespace(exit_status=0, stdout="ok", stderr="")
        def close(self): self.closed = True
        async def wait_closed(self): return None

    connection = Connection()
    async def connect(*args, **kwargs):
        calls.append(("connect", args, kwargs))
        return connection

    credentials = Credentials()
    adapter = AsyncSSHRemoteAccess(
        inventory(), credentials, max_concurrent_hosts=2, connector=connect,
        strict_host_keys=False,
    )
    await adapter.run("app-01", RemoteCommand("status", ("true",)))
    await adapter.run("app-01", RemoteCommand("status", ("true",)))
    connect_calls = [call for call in calls if call[0] == "connect"]
    assert len(connect_calls) == 1
    assert connect_calls[0][2]["known_hosts"] == ()
    assert connect_calls[0][2]["password"] == "demo-password"
    assert len(credentials.references) == 1
    await adapter.close()


@pytest.mark.asyncio
async def test_asyncssh_authentication_failure_is_typed_and_sanitized():
    async def reject(*args, **kwargs):
        raise asyncssh.PermissionDenied("details must stay internal")

    adapter = AsyncSSHRemoteAccess(
        inventory(), Credentials(), max_concurrent_hosts=1, connector=reject,
        strict_host_keys=False,
    )
    with pytest.raises(RemoteAccessError) as caught:
        await adapter.run("app-01", RemoteCommand("status", ("true",)))
    assert caught.value.code == "ssh_authentication_failed"
    assert caught.value.retryable is False
    assert "details" not in caught.value.safe_message


@pytest.mark.asyncio
async def test_started_write_timeout_is_unknown_and_never_replayed():
    calls = 0
    class Connection:
        def is_closed(self): return False
        async def run(self, command, **kwargs):
            nonlocal calls
            calls += 1
            raise TimeoutError
        def close(self): pass
    async def connect(*args, **kwargs): return Connection()
    adapter = AsyncSSHRemoteAccess(
        inventory(), Credentials(), max_concurrent_hosts=1, connector=connect,
        strict_host_keys=False,
    )
    result = await adapter.run_shell(
        "app-01",
        ControlledShellCommand("restart", "supervisorctl restart order-service", "bash", "/home/fleetops"),
        timeout_seconds=5,
    )
    assert result.dispatch_status is DispatchStatus.UNKNOWN
    assert result.effect_status is EffectStatus.UNKNOWN
    assert result.error_code == "remote_write_timeout_unknown"
    assert calls == 1


@pytest.mark.asyncio
async def test_started_write_cancellation_is_unknown_instead_of_safe_cancelled():
    class Connection:
        def is_closed(self): return False
        async def run(self, command, **kwargs): raise asyncio.CancelledError
        def close(self): pass
    async def connect(*args, **kwargs): return Connection()
    adapter = AsyncSSHRemoteAccess(
        inventory(), Credentials(), max_concurrent_hosts=1, connector=connect,
        strict_host_keys=False,
    )
    result = await adapter.run_shell(
        "app-01",
        ControlledShellCommand("restart", "supervisorctl restart order-service", "bash", "/home/fleetops"),
        timeout_seconds=5,
    )
    assert result.dispatch_status is DispatchStatus.UNKNOWN
    assert result.effect_status is EffectStatus.UNKNOWN
    assert result.error_code == "remote_write_cancelled_unknown"
