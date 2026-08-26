"""One-confirmation, ordered remote command execution."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from fleetops.application.ports.remote_access import (
    ControlledShellCommand, DispatchStatus, EffectStatus, RemoteAccess,
    RemoteAccessError, RemoteCommand,
)
from fleetops.application.services.prepared_action_service import RemoteHostExecutionSnapshot


class RemoteVerification(Protocol):
    command_id: str
    argv: tuple[str, ...]
    timeout_seconds: float


@dataclass(frozen=True, slots=True)
class RemoteExecutionRequest:
    target_ids: tuple[str, ...]
    command: str
    working_directory: str | None
    timeout_seconds: float
    verification_commands: tuple[RemoteVerification, ...]


class RemoteExecutionService:
    def __init__(self, remote: RemoteAccess) -> None:
        self._remote = remote

    async def freeze_hosts(
        self, target_ids: tuple[str, ...]
    ) -> tuple[RemoteHostExecutionSnapshot, ...]:
        hosts = []
        for target_id in target_ids:
            spec = await self._remote.connection_spec(target_id)
            if spec.machine_id != target_id or spec.host_key is None:
                raise RemoteAccessError(
                    "remote_host_snapshot_unavailable",
                    "Managed host identity could not be frozen",
                    retryable=False,
                )
            hosts.append(RemoteHostExecutionSnapshot(
                machine_id=spec.machine_id, configuration_revision=spec.config_revision,
                host_key_fingerprint=f"{spec.host_key.algorithm}:{spec.host_key.fingerprint}",
                working_directory=spec.working_directory,
            ))
        return tuple(hosts)

    async def snapshot_is_current(
        self, hosts: tuple[RemoteHostExecutionSnapshot, ...]
    ) -> bool:
        return hosts == await self.freeze_hosts(tuple(item.machine_id for item in hosts))

    async def execute(
        self, request: RemoteExecutionRequest, *,
        working_directories: dict[str, str] | None = None,
    ) -> tuple[dict[str, object], ...]:
        results: list[dict[str, object]] = []
        for target_id in request.target_ids:
            working_directory = (
                request.working_directory
                or (working_directories or {}).get(target_id)
            )
            if working_directory is None:
                working_directory = (await self._remote.connection_spec(target_id)).working_directory
            try:
                main = await self._remote.run_shell(
                    target_id,
                    ControlledShellCommand(
                        "remote-execute", request.command, "bash", working_directory,
                    ),
                    timeout_seconds=request.timeout_seconds,
                )
            except RemoteAccessError as exc:
                results.append(_failure_result(target_id, exc))
                continue
            verifications: list[dict[str, object]] = []
            if (
                main.dispatch_status is DispatchStatus.ACKNOWLEDGED
                and main.effect_status is EffectStatus.SUCCEEDED
                and main.exit_status == 0
            ):
                for verification in request.verification_commands:
                    try:
                        observed = await self._remote.run(
                            target_id,
                            RemoteCommand(
                                verification.command_id,
                                verification.argv,
                                working_directory=working_directory,
                            ),
                            timeout_seconds=verification.timeout_seconds,
                        )
                        verifications.append({
                            "command_id": verification.command_id,
                            "argv": verification.argv,
                            "exit_status": observed.exit_status,
                            "stdout": observed.stdout,
                            "stderr": observed.stderr,
                            "duration_ms": observed.duration_ms,
                            "status": "passed" if observed.exit_status == 0 else "failed",
                            "error_code": None,
                        })
                    except RemoteAccessError as exc:
                        verifications.append({
                            "command_id": verification.command_id,
                            "argv": verification.argv,
                            "exit_status": None,
                            "stdout": "",
                            "stderr": "",
                            "duration_ms": 0,
                            "status": "failed",
                            "error_code": exc.code,
                        })
            results.append({
                "target_id": target_id,
                "working_directory": working_directory,
                "dispatch_status": main.dispatch_status.value,
                "effect_status": main.effect_status.value,
                "exit_status": main.exit_status,
                "stdout": main.stdout,
                "stderr": main.stderr,
                "duration_ms": main.duration_ms,
                "error_code": main.error_code,
                "verifications": tuple(verifications),
            })
        return tuple(results)

    async def verify_only(
        self,
        target_ids: tuple[str, ...],
        verifications: tuple[RemoteVerification, ...],
        *,
        working_directories: dict[str, str],
    ) -> tuple[dict[str, object], ...]:
        outcomes: list[dict[str, object]] = []
        for target_id in target_ids:
            observations: list[dict[str, object]] = []
            for verification in verifications:
                try:
                    observed = await self._remote.run(
                        target_id,
                        RemoteCommand(
                            verification.command_id,
                            verification.argv,
                            working_directory=working_directories[target_id],
                        ),
                        timeout_seconds=verification.timeout_seconds,
                    )
                except RemoteAccessError as exc:
                    observations.append({
                        "command_id": verification.command_id,
                        "argv": verification.argv,
                        "exit_status": None,
                        "stdout": "",
                        "stderr": "",
                        "duration_ms": 0,
                        "status": "failed",
                        "error_code": exc.code,
                    })
                else:
                    observations.append({
                        "command_id": verification.command_id,
                        "argv": verification.argv,
                        "exit_status": observed.exit_status,
                        "stdout": observed.stdout,
                        "stderr": observed.stderr,
                        "duration_ms": observed.duration_ms,
                        "status": "passed" if observed.exit_status == 0 else "failed",
                        "error_code": None,
                    })
            outcomes.append({
                "target_id": target_id,
                "working_directory": working_directories[target_id],
                "verifications": tuple(observations),
            })
        return tuple(outcomes)


def _failure_result(target_id: str, error: RemoteAccessError) -> dict[str, object]:
    return {
        "target_id": target_id,
        "working_directory": "",
        "dispatch_status": error.dispatch_status.value,
        "effect_status": error.effect_status.value,
        "exit_status": None,
        "stdout": "",
        "stderr": "",
        "duration_ms": 0,
        "error_code": error.code,
        "verifications": (),
    }
