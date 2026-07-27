from __future__ import annotations

from dataclasses import dataclass

import pytest

from fleetops.agent_runtime.events import EventEmitter
from fleetops.agent_runtime.run_context import CancellationToken
from fleetops.application.ports.remote_access import (
    ControlledShellResult,
    DispatchStatus,
    EffectStatus,
    RemoteCommandResult,
)
from fleetops.application.services.controlled_execution_service import ControlledExecutionService
from fleetops.testing.fake_event_sink import MemoryEventSink
from fleetops.testing.fake_ports import MemoryAuditPort
from fleetops.tools.builtin.linux_execute_controlled_commands import ExecuteControlledCommandsInput
from fleetops.tools.core.types import ToolExecutionContext
from tests.unit.tools.test_linux_execute_controlled_commands import plan_payload


@dataclass
class ScriptedRemote:
    verification_exit: int = 0
    unknown_first_write: bool = False

    def __post_init__(self) -> None:
        self.write_calls: list[tuple[str, str]] = []
        self.write_directories: list[str] = []
        self.read_calls: list[tuple[str, str]] = []

    async def run_shell(self, host_id, command, *, timeout_seconds):
        del timeout_seconds
        self.write_calls.append((host_id, command.command_id))
        self.write_directories.append(command.working_directory)
        if self.unknown_first_write and len(self.write_calls) == 1:
            return ControlledShellResult(
                host_id,
                command.command_id,
                DispatchStatus.UNKNOWN,
                EffectStatus.UNKNOWN,
                None,
                "",
                "",
                1,
                "remote_write_transport_unknown",
            )
        return ControlledShellResult(
            host_id,
            command.command_id,
            DispatchStatus.ACKNOWLEDGED,
            EffectStatus.SUCCEEDED,
            0,
            "ok",
            "",
            1,
        )

    async def run(self, host_id, command, *, timeout_seconds=None):
        del timeout_seconds
        self.read_calls.append((host_id, command.command_id))
        return RemoteCommandResult(
            host_id, command.command_id, self.verification_exit, "healthy", "", 1
        )


def context() -> ToolExecutionContext:
    return ToolExecutionContext(
        run_id="run-1",
        actor_id="fleetops-console",
        environment_id="demo",
        target_ids=("app-01", "app-02"),
        attempt=1,
        call_id="call-1",
        session_id="session-1",
        session_revision=2,
        plan_id="plan-1",
        action_plan_hash="a" * 64,
        approval_id="approval-1",
        authorization_id="authorization-1",
        cancellation=CancellationToken(),
        events=EventEmitter("run-1", MemoryEventSink()),
    )


@pytest.mark.asyncio
async def test_canary_verification_failure_stops_before_second_write():
    remote = ScriptedRemote(verification_exit=1)
    result = await ControlledExecutionService(
        remote, MemoryAuditPort(), "/home/fleetops"
    ).execute(
        ExecuteControlledCommandsInput.model_validate(plan_payload()), context()
    )

    assert result["execution_status"] == "stopped"
    assert result["stop_reason"] == "controlled_verification_failed"
    assert remote.write_calls == [("app-01", "write-app-01")]
    assert result["not_started_target_ids"] == ("app-02",)


@pytest.mark.asyncio
async def test_unknown_canary_is_single_attempt_and_stops_spread():
    remote = ScriptedRemote(unknown_first_write=True)
    result = await ControlledExecutionService(
        remote, MemoryAuditPort(), "/home/fleetops"
    ).execute(
        ExecuteControlledCommandsInput.model_validate(plan_payload()), context()
    )

    assert result["execution_status"] == "unknown"
    assert result["stop_reason"] == "remote_write_transport_unknown"
    assert remote.write_calls == [("app-01", "write-app-01")]
    assert not remote.read_calls


@pytest.mark.asyncio
async def test_all_targets_run_serially_only_after_canary_verification():
    remote = ScriptedRemote()
    result = await ControlledExecutionService(
        remote, MemoryAuditPort(), "/home/fleetops"
    ).execute(
        ExecuteControlledCommandsInput.model_validate(plan_payload()), context()
    )

    assert result["execution_status"] == "completed"
    assert result["completed_target_ids"] == ("app-01", "app-02")
    assert remote.write_calls == [
        ("app-01", "write-app-01"),
        ("app-02", "write-app-02"),
    ]
    assert remote.write_directories == ["/home/fleetops", "/home/fleetops"]
    assert remote.read_calls == [
        ("app-01", "verify-app-01"),
        ("app-02", "verify-app-02"),
    ]


@pytest.mark.asyncio
async def test_write_step_started_audit_failure_prevents_remote_dispatch():
    remote = ScriptedRemote()
    result = await ControlledExecutionService(
        remote,
        MemoryAuditPort(fail_on_event="write_step_started"),
        "/home/fleetops",
    ).execute(ExecuteControlledCommandsInput.model_validate(plan_payload()), context())

    assert result["stop_reason"] == "controlled_step_audit_failed"
    assert remote.write_calls == []
