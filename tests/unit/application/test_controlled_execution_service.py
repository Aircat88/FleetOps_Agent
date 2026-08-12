from __future__ import annotations

from dataclasses import dataclass

import pytest

from fleetops.agent_runtime.events import EventEmitter, RuntimeEventType
from fleetops.agent_runtime.run_context import CancellationToken
from fleetops.application.ports.remote_access import (
    ControlledShellResult,
    DispatchStatus,
    EffectStatus,
    RemoteCommandResult,
)
from fleetops.application.services.controlled_execution_service import (
    ControlledExecutionService,
    ExecutionCorrelation,
)
from fleetops.testing.fake_event_sink import MemoryEventSink
from fleetops.testing.fake_ports import MemoryAuditPort
from fleetops.tools.builtin.linux_execute_controlled_commands import ExecuteControlledCommandsInput
from tests.unit.tools.test_linux_execute_controlled_commands import plan_payload


@dataclass
class ScriptedRemote:
    verification_exit: int = 0
    unknown_first_write: bool = False
    write_stdout: str = "ok"
    write_stderr: str = ""

    def __post_init__(self) -> None:
        self.write_calls: list[tuple[str, str]] = []
        self.write_commands: list[str] = []
        self.write_directories: list[str] = []
        self.read_calls: list[tuple[str, str]] = []

    async def run_shell(self, host_id, command, *, timeout_seconds):
        del timeout_seconds
        self.write_calls.append((host_id, command.command_id))
        self.write_commands.append(command.command_text)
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
            self.write_stdout,
            self.write_stderr,
            1,
        )

    async def run(self, host_id, command, *, timeout_seconds=None):
        del timeout_seconds
        self.read_calls.append((host_id, command.command_id))
        return RemoteCommandResult(
            host_id, command.command_id, self.verification_exit, "healthy", "", 1
        )


def context() -> ExecutionCorrelation:
    cancellation = CancellationToken()
    events = EventEmitter("run-1", MemoryEventSink())

    async def emit_event(event_type: str, payload: dict[str, object]) -> object:
        return await events.emit(RuntimeEventType(event_type), payload)

    return ExecutionCorrelation(
        run_id="run-1",
        actor_id="fleetops-console",
        environment_id="demo",
        call_id="call-1",
        session_id="session-1",
        session_revision=2,
        prepared_action_id="action-1",
        prepared_action_hash="a" * 64,
        approval_id="approval-1",
        authorization_id="authorization-1",
        raise_if_cancelled=cancellation.raise_if_cancelled,
        emit_event=emit_event,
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


def nginx_recovery_payload() -> dict:
    return {
        "goal": "restore gateway configuration",
        "summary": "restore known-good Nginx configuration",
        "service_id": "gateway-service",
        "target_ids": ["gateway-01"],
        "expected_impact": "Nginx reloads its configuration",
        "batches": [
            {
                "batch_id": "canary",
                "target_ids": ["gateway-01"],
                "write_steps": [
                    {
                        "step_id": "restore-gateway",
                        "target_id": "gateway-01",
                        "command": {
                            "executable": "/usr/local/sbin/fleetops-restore-nginx-config",
                            "argv": [],
                            "elevation": "sudo_non_interactive",
                        },
                        "timeout_seconds": 10,
                        "purpose": "restore and validate the known-good configuration",
                        "expected_effect": "valid configuration is restored and loaded",
                    }
                ],
                "verification_steps": [
                    {
                        "kind": "step_result",
                        "step_id": "verify-helper",
                        "target_id": "gateway-01",
                        "source_step_id": "restore-gateway",
                        "purpose": "verify the helper's embedded Nginx validation",
                        "assertion": {
                            "expected_exit_status": 0,
                            "stderr_contains": [
                                "syntax is ok",
                                "test is successful",
                            ],
                        },
                    },
                    {
                        "kind": "command",
                        "step_id": "verify-loopback",
                        "target_id": "gateway-01",
                        "argv": ["curl", "-fsS", "http://127.0.0.1:8080/health"],
                        "timeout_seconds": 5,
                        "purpose": "verify the gateway health endpoint",
                        "assertion": {"expected_exit_status": 0},
                    },
                ],
            }
        ],
    }


@pytest.mark.asyncio
async def test_step_result_verifies_helper_stderr_without_second_remote_read():
    remote = ScriptedRemote(
        write_stderr=(
            "nginx: the configuration file /etc/nginx/nginx.conf syntax is ok\n"
            "nginx: configuration file /etc/nginx/nginx.conf test is successful\n"
        )
    )
    result = await ControlledExecutionService(
        remote, MemoryAuditPort(), "/home/fleetops"
    ).execute(
        ExecuteControlledCommandsInput.model_validate(nginx_recovery_payload()),
        context(),
    )

    assert result["execution_status"] == "completed"
    assert remote.write_commands == [
        "sudo -n /usr/local/sbin/fleetops-restore-nginx-config"
    ]
    assert remote.read_calls == [("gateway-01", "verify-loopback")]
    helper_verification = result["step_results"][1]
    assert helper_verification["assertion_passed"] is True
    assert helper_verification["duration_ms"] == 0


@pytest.mark.asyncio
async def test_failed_helper_output_assertion_stops_before_remote_health_check():
    remote = ScriptedRemote(write_stderr="nginx validation output missing")
    result = await ControlledExecutionService(
        remote, MemoryAuditPort(), "/home/fleetops"
    ).execute(
        ExecuteControlledCommandsInput.model_validate(nginx_recovery_payload()),
        context(),
    )

    assert result["execution_status"] == "stopped"
    assert result["stop_reason"] == "controlled_verification_failed"
    assert remote.read_calls == []
