from __future__ import annotations

import pytest

from fleetops.application.managed_host_contracts import HostKeyFingerprint
from fleetops.application.ports.remote_access import (
    ControlledShellResult, DispatchStatus, EffectStatus, MachineConnectionSpec,
    RemoteAccessError, RemoteCommandResult,
)
from fleetops.application.services.remote_execution_service import (
    RemoteExecutionRequest, RemoteExecutionService,
)
from fleetops.domain.machine import CredentialRef
from fleetops.tools.builtin.remote_execute import RemoteVerificationCommand


class RecordingRemote:
    def __init__(self, *, unknown_second_host: bool = False) -> None:
        self.shell_calls: list[tuple[str, str, str]] = []
        self.verification_calls: list[tuple[str, tuple[str, ...], str | None]] = []
        self.unknown_second_host = unknown_second_host

    async def connection_spec(self, host_id: str) -> MachineConnectionSpec:
        return MachineConnectionSpec(
            machine_id=host_id, address="127.0.0.1", port=22, username="ops",
            credential_ref=CredentialRef(ref=f"credential-{host_id}", version=1),
            config_revision=7, connect_timeout_seconds=10, command_timeout_seconds=30,
            working_directory=f"/srv/{host_id}",
            host_key=HostKeyFingerprint(
                algorithm="ssh-ed25519", fingerprint=f"SHA256:{host_id}"
            ),
        )

    async def run_shell(self, host_id, command, *, timeout_seconds):
        self.shell_calls.append((host_id, command.command_text, command.working_directory))
        if self.unknown_second_host and host_id == "app-02":
            return ControlledShellResult(
                host_id, command.command_id, DispatchStatus.UNKNOWN, EffectStatus.UNKNOWN,
                None, "", "", 0, "remote_write_timeout_unknown",
            )
        return ControlledShellResult(
            host_id, command.command_id, DispatchStatus.ACKNOWLEDGED, EffectStatus.SUCCEEDED,
            0, f"done:{host_id}\n", "", 4,
        )

    async def run(self, host_id, command, *, timeout_seconds):
        self.verification_calls.append((host_id, command.argv, command.working_directory))
        return RemoteCommandResult(host_id, command.command_id, 0, "verified\n", "", 2)


def request() -> RemoteExecutionRequest:
    return RemoteExecutionRequest(
        target_ids=("app-01", "app-02"), command="./deploy.sh", working_directory=None,
        timeout_seconds=30,
        verification_commands=(RemoteVerificationCommand(
            command_id="deployment-check", argv=("test", "-f", "deployed"),
        ),),
    )


@pytest.mark.asyncio
async def test_remote_execution_preserves_target_order_and_runs_declared_verification():
    remote = RecordingRemote()
    results = await RemoteExecutionService(remote).execute(
        request(), working_directories={"app-01": "/srv/app-01", "app-02": "/srv/app-02"},
    )

    assert remote.shell_calls == [
        ("app-01", "./deploy.sh", "/srv/app-01"),
        ("app-02", "./deploy.sh", "/srv/app-02"),
    ]
    assert remote.verification_calls == [
        ("app-01", ("test", "-f", "deployed"), "/srv/app-01"),
        ("app-02", ("test", "-f", "deployed"), "/srv/app-02"),
    ]
    assert [item["target_id"] for item in results] == ["app-01", "app-02"]
    assert all(item["verifications"][0]["status"] == "passed" for item in results)


@pytest.mark.asyncio
async def test_unknown_effect_keeps_per_host_result_and_skips_verification():
    remote = RecordingRemote(unknown_second_host=True)
    results = await RemoteExecutionService(remote).execute(request())

    assert results[0]["effect_status"] == EffectStatus.SUCCEEDED.value
    assert results[1]["effect_status"] == EffectStatus.UNKNOWN.value
    assert results[1]["error_code"] == "remote_write_timeout_unknown"
    assert remote.verification_calls == [
        ("app-01", ("test", "-f", "deployed"), "/srv/app-01"),
    ]


@pytest.mark.asyncio
async def test_reconciliation_verification_uses_the_frozen_working_directory():
    remote = RecordingRemote()
    results = await RemoteExecutionService(remote).verify_only(
        ("app-01",),
        (RemoteVerificationCommand(
            command_id="deployment-check",
            argv=("test", "-f", "deployed"),
        ),),
        working_directories={"app-01": "/srv/app-01"},
    )

    assert results[0]["working_directory"] == "/srv/app-01"
    assert results[0]["verifications"][0]["status"] == "passed"
    assert remote.verification_calls == [
        ("app-01", ("test", "-f", "deployed"), "/srv/app-01"),
    ]


@pytest.mark.asyncio
async def test_remote_execution_rejects_untrusted_host_snapshot():
    class UntrustedRemote(RecordingRemote):
        async def connection_spec(self, host_id: str) -> MachineConnectionSpec:
            spec = await super().connection_spec(host_id)
            return MachineConnectionSpec(
                machine_id=spec.machine_id, address=spec.address, port=spec.port,
                username=spec.username, credential_ref=spec.credential_ref,
                config_revision=spec.config_revision,
                connect_timeout_seconds=spec.connect_timeout_seconds,
                command_timeout_seconds=spec.command_timeout_seconds,
                working_directory=spec.working_directory, host_key=None,
            )

    with pytest.raises(RemoteAccessError, match="identity could not be frozen"):
        await RemoteExecutionService(UntrustedRemote()).freeze_hosts(("app-01",))
