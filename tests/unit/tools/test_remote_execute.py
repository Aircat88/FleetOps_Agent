from __future__ import annotations

from types import SimpleNamespace

import pytest

from fleetops.application.managed_host_contracts import HostKeyFingerprint
from fleetops.application.ports.remote_access import (
    ControlledShellCommand, ControlledShellResult, DispatchStatus, EffectStatus,
    MachineConnectionSpec, RemoteCommand, RemoteCommandResult,
)
from fleetops.application.services.prepared_action_service import (
    RemoteExecutionSnapshot, RemoteHostExecutionSnapshot,
)
from fleetops.domain.machine import CredentialRef
from fleetops.application.services.remote_execution_service import RemoteExecutionService
from fleetops.tools.builtin.remote_execute import RemoteExecuteInput, RemoteExecuteTool
from fleetops.tools.core.types import ReconcileContext, ToolExecutionContext, ToolStatus


class FakeRemote:
    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        self.spec = MachineConnectionSpec(
            machine_id="app-01", address="127.0.0.1", port=22, username="ops",
            credential_ref=CredentialRef(ref="credential", version=1), config_revision=4,
            connect_timeout_seconds=10, command_timeout_seconds=30, working_directory="/srv/app",
            host_key=HostKeyFingerprint(algorithm="ssh-ed25519", fingerprint="SHA256:test"),
        )

    async def connection_spec(self, host_id):
        return self.spec

    async def run_shell(self, host_id, command, *, timeout_seconds):
        self.calls.append((host_id, command.command_text))
        return ControlledShellResult(
            host_id, command.command_id, DispatchStatus.ACKNOWLEDGED, EffectStatus.SUCCEEDED,
            0, "done\n", "", 5,
        )

    async def run(self, host_id, command, *, timeout_seconds):
        return RemoteCommandResult(host_id, command.command_id, 0, "verified\n", "", 2)


@pytest.mark.asyncio
async def test_remote_execute_runs_frozen_command_and_declared_verification():
    remote = FakeRemote()
    service = RemoteExecutionService(remote)
    tool = RemoteExecuteTool(service)
    request = RemoteExecuteInput.model_validate({
        "target_ids": ["app-01"], "command": "./deploy.sh", "description": "deploy app",
        "timeout_seconds": 30,
        "verification_commands": [{"command_id": "check", "argv": ["test", "-f", "/srv/app/deployed"]}],
    })
    snapshot = RemoteExecutionSnapshot(
        hosts=(RemoteHostExecutionSnapshot(
            machine_id="app-01", configuration_revision=4,
            host_key_fingerprint="ssh-ed25519:SHA256:test", working_directory="/srv/app",
        ),),
        command="./deploy.sh", working_directories=("/srv/app",),
        verification_commands=(("test", "-f", "/srv/app/deployed"),),
    )
    result = await tool.execute(request, ToolExecutionContext(
        run_id="run", actor_id="actor", environment_id="demo", target_ids=("app-01",),
        attempt=1, session_id="session", execution_snapshot=snapshot,
    ))

    assert result.target_results[0].status is ToolStatus.SUCCESS
    assert result.data["results"][0]["verifications"][0]["status"] == "passed"
    assert remote.calls == [("app-01", "./deploy.sh")]


def test_remote_shell_is_explicitly_executed_by_bash():
    rendered = ControlledShellCommand(
        "command",
        "items=(one two); [[ ${#items[@]} -eq 2 ]]",
        "bash",
        "/srv/app",
    ).render()

    assert rendered.startswith("bash --noprofile --norc -c ")
    assert "cd -- /srv/app" in rendered
    assert "items=(one two)" in rendered


def test_remote_verification_is_read_only_and_can_run_in_a_frozen_directory():
    request = RemoteExecuteInput.model_validate({
        "target_ids": ["app-01"],
        "command": "./deploy.sh",
        "description": "deploy app",
        "verification_commands": [{
            "command_id": "check",
            "argv": ["test", "-f", "deployed"],
        }],
    })

    assert request.verification_commands[0].argv == ("test", "-f", "deployed")
    assert RemoteCommand(
        "check",
        ("test", "-f", "deployed"),
        working_directory="/srv/app",
    ).render().startswith("bash --noprofile --norc -c ")
    with pytest.raises(ValueError, match="read-only"):
        RemoteExecuteInput.model_validate({
            "target_ids": ["app-01"],
            "command": "./deploy.sh",
            "description": "deploy app",
            "verification_commands": [{
                "command_id": "mutate",
                "argv": ["rm", "-f", "deployed"],
            }],
        })


@pytest.mark.asyncio
async def test_remote_execute_reconcile_returns_verified_observations_without_replaying_command():
    remote = FakeRemote()
    tool = RemoteExecuteTool(RemoteExecutionService(remote))
    request = RemoteExecuteInput.model_validate({
        "target_ids": ["app-01"],
        "command": "./deploy.sh",
        "description": "deploy app",
        "verification_commands": [{
            "command_id": "check",
            "argv": ["test", "-f", "deployed"],
        }],
    })
    snapshot = RemoteExecutionSnapshot(
        hosts=(RemoteHostExecutionSnapshot(
            machine_id="app-01",
            configuration_revision=4,
            host_key_fingerprint="ssh-ed25519:SHA256:test",
            working_directory="/srv/app",
        ),),
        command="./deploy.sh",
        working_directories=("/srv/app",),
        verification_commands=(("test", "-f", "deployed"),),
    )

    reconciliation = await tool.reconcile(
        SimpleNamespace(
            normalized_arguments=request.model_dump(mode="json"),
            execution_snapshot=snapshot,
        ),
        ReconcileContext("run", "session", "call", "call:reconcile"),
    )

    assert reconciliation.effect_state == "known"
    assert reconciliation.output is not None
    assert reconciliation.output.data["reconciliation"][0]["verifications"][0]["status"] == "passed"
    assert remote.calls == []
