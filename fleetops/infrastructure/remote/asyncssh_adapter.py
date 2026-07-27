"""Strict-host-key AsyncSSH adapter with per-host connection reuse."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import time
from typing import Any

import asyncssh

from fleetops.application.ports.remote_access import (
    ControlledShellCommand,
    ControlledShellResult,
    DispatchStatus,
    EffectStatus,
    RemoteAccessError,
    RemoteCommand,
    RemoteCommandResult,
)
from fleetops.application.services.inventory_service import InventoryService


Connector = Callable[..., Awaitable[Any]]


class AsyncSSHRemoteAccess:
    def __init__(
        self,
        inventory: InventoryService,
        *,
        max_concurrent_hosts: int,
        connector: Connector | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_concurrent_hosts <= 0:
            raise ValueError("max_concurrent_hosts must be positive")
        if connector is None:
            connector = asyncssh.connect
        self._inventory = inventory
        self._connector = connector
        self._clock = clock
        self._semaphore = asyncio.Semaphore(max_concurrent_hosts)
        self._connections: dict[str, Any] = {}
        self._connection_locks: dict[str, asyncio.Lock] = {}

    async def run(
        self,
        host_id: str,
        command: RemoteCommand,
        *,
        timeout_seconds: float | None = None,
    ) -> RemoteCommandResult:
        async with self._semaphore:
            started = self._clock()
            connection = await self._connection(host_id)
            timeout = timeout_seconds or self._inventory.inventory.ssh.command_timeout_seconds
            try:
                result = await connection.run(
                    command.render(), check=False, timeout=timeout
                )
            except asyncio.CancelledError:
                raise
            except asyncio.TimeoutError as exc:
                raise RemoteAccessError(
                    "remote_timeout", "Remote command timed out", retryable=True
                ) from exc
            except Exception as exc:
                self._discard(host_id)
                raise RemoteAccessError(
                    "remote_transport_failed",
                    "Remote transport failed",
                    retryable=True,
                ) from exc
            return RemoteCommandResult(
                host_id=host_id,
                command_id=command.command_id,
                exit_status=int(result.exit_status),
                stdout=str(result.stdout),
                stderr=str(result.stderr),
                duration_ms=max(0, int((self._clock() - started) * 1000)),
            )

    async def run_shell(
        self,
        host_id: str,
        command: ControlledShellCommand,
        *,
        timeout_seconds: float,
    ) -> ControlledShellResult:
        """Single-attempt write transport; started failures are always unknown."""

        async with self._semaphore:
            started = self._clock()
            connection = await self._connection(host_id)
            try:
                result = await connection.run(
                    command.render(), check=False, timeout=timeout_seconds
                )
            except asyncio.CancelledError:
                return ControlledShellResult(
                    host_id,
                    command.command_id,
                    DispatchStatus.UNKNOWN,
                    EffectStatus.UNKNOWN,
                    None,
                    "",
                    "",
                    max(0, int((self._clock() - started) * 1000)),
                    "remote_write_cancelled_unknown",
                )
            except asyncio.TimeoutError:
                return ControlledShellResult(
                    host_id,
                    command.command_id,
                    DispatchStatus.UNKNOWN,
                    EffectStatus.UNKNOWN,
                    None,
                    "",
                    "",
                    max(0, int((self._clock() - started) * 1000)),
                    "remote_write_timeout_unknown",
                )
            except Exception:
                self._discard(host_id)
                return ControlledShellResult(
                    host_id,
                    command.command_id,
                    DispatchStatus.UNKNOWN,
                    EffectStatus.UNKNOWN,
                    None,
                    "",
                    "",
                    max(0, int((self._clock() - started) * 1000)),
                    "remote_write_transport_unknown",
                )
            exit_status = int(result.exit_status)
            return ControlledShellResult(
                host_id,
                command.command_id,
                DispatchStatus.ACKNOWLEDGED,
                EffectStatus.SUCCEEDED if exit_status == 0 else EffectStatus.FAILED,
                exit_status,
                str(result.stdout),
                str(result.stderr),
                max(0, int((self._clock() - started) * 1000)),
            )

    async def _connection(self, host_id: str) -> Any:
        host = self._inventory.host(host_id)
        lock = self._connection_locks.setdefault(host_id, asyncio.Lock())
        async with lock:
            existing = self._connections.get(host_id)
            if existing is not None and not existing.is_closed():
                return existing
            ssh = self._inventory.inventory.ssh
            if not ssh.known_hosts_file.is_file() or not ssh.identity_file.is_file():
                raise RemoteAccessError(
                    "ssh_configuration_unavailable",
                    "Managed SSH credentials or known-hosts data is unavailable",
                    retryable=False,
                )
            try:
                connection = await self._connector(
                    host.address,
                    port=host.port,
                    username=ssh.username,
                    client_keys=[str(ssh.identity_file)],
                    known_hosts=str(ssh.known_hosts_file),
                    connect_timeout=ssh.connect_timeout_seconds,
                )
            except asyncio.CancelledError:
                raise
            except asyncssh.HostKeyNotVerifiable as exc:
                raise RemoteAccessError(
                    "ssh_host_key_not_verifiable",
                    "SSH host-key verification failed",
                    retryable=False,
                ) from exc
            except asyncssh.PermissionDenied as exc:
                raise RemoteAccessError(
                    "ssh_authentication_failed",
                    "SSH authentication failed",
                    retryable=False,
                ) from exc
            except Exception as exc:
                raise RemoteAccessError(
                    "ssh_connection_failed",
                    "SSH connection failed",
                    retryable=True,
                ) from exc
            self._connections[host_id] = connection
            return connection

    def _discard(self, host_id: str) -> None:
        connection = self._connections.pop(host_id, None)
        if connection is not None:
            connection.close()

    async def close(self) -> None:
        connections = tuple(self._connections.values())
        self._connections.clear()
        for connection in connections:
            connection.close()
        await asyncio.gather(
            *(connection.wait_closed() for connection in connections),
            return_exceptions=True,
        )
