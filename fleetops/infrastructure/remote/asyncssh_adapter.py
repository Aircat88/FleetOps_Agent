"""AsyncSSH adapter with per-machine credentials and explicit identity risk."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import time
import hashlib
from pathlib import PurePosixPath
from uuid import uuid4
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
    FileTransferResult,
)
from fleetops.application.services.inventory_service import InventoryService
from fleetops.application.ports.credential_store import CredentialKind, CredentialStore


Connector = Callable[..., Awaitable[Any]]


class AsyncSSHRemoteAccess:
    def __init__(
        self,
        inventory: InventoryService,
        credentials: CredentialStore,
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
        self._credentials = credentials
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
            timeout = timeout_seconds or self._inventory.connection_spec(host_id).command_timeout_seconds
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
        spec = self._inventory.connection_spec(host_id)
        lock = self._connection_locks.setdefault(host_id, asyncio.Lock())
        async with lock:
            existing = self._connections.get(host_id)
            if existing is not None and not existing.is_closed():
                return existing
            credential = await self._credentials.resolve(spec.credential_ref)
            authentication = (
                {"password": credential.reveal()}
                if credential.kind is CredentialKind.PASSWORD
                else {"client_keys": [credential.reveal()]}
            )
            try:
                connection = await self._connector(
                    spec.address,
                    port=spec.port,
                    username=spec.username,
                    known_hosts=None,
                    connect_timeout=spec.connect_timeout_seconds,
                    **authentication,
                )
            except asyncio.CancelledError:
                raise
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

    async def upload(
        self, host_id: str, remote_path: str, content: bytes, *, overwrite: bool
    ) -> FileTransferResult:
        _require_remote_path(remote_path)
        digest = hashlib.sha256(content).hexdigest()
        async with self._semaphore:
            connection = await self._connection(host_id)
            temporary = f"{remote_path}.fleetops-{uuid4().hex}.tmp"
            try:
                async with connection.start_sftp_client() as sftp:
                    if not overwrite:
                        try:
                            await sftp.stat(remote_path)
                        except (FileNotFoundError, asyncssh.SFTPNoSuchFile):
                            pass
                        else:
                            raise RemoteAccessError(
                                "remote_file_exists", "Remote destination already exists",
                                retryable=False,
                            )
                    async with sftp.open(temporary, "wb") as stream:
                        await stream.write(content)
                    await sftp.rename(temporary, remote_path)
            except RemoteAccessError:
                raise
            except asyncio.CancelledError:
                return FileTransferResult(host_id, remote_path, len(content), digest, DispatchStatus.UNKNOWN, EffectStatus.UNKNOWN, error_code="sftp_upload_cancelled_unknown")
            except Exception:
                return FileTransferResult(host_id, remote_path, len(content), digest, DispatchStatus.UNKNOWN, EffectStatus.UNKNOWN, error_code="sftp_upload_unknown")
        return FileTransferResult(host_id, remote_path, len(content), digest, DispatchStatus.ACKNOWLEDGED, EffectStatus.SUCCEEDED)

    async def download(self, host_id: str, remote_path: str) -> FileTransferResult:
        _require_remote_path(remote_path)
        async with self._semaphore:
            try:
                connection = await self._connection(host_id)
                async with connection.start_sftp_client() as sftp:
                    async with sftp.open(remote_path, "rb") as stream:
                        content = await stream.read()
            except asyncio.CancelledError:
                raise
            except FileNotFoundError as exc:
                raise RemoteAccessError("remote_file_not_found", "Remote file was not found", retryable=False) from exc
            except Exception as exc:
                raise RemoteAccessError("sftp_download_failed", "Remote file download failed", retryable=True) from exc
        return FileTransferResult(host_id, remote_path, len(content), hashlib.sha256(content).hexdigest(), DispatchStatus.ACKNOWLEDGED, EffectStatus.SUCCEEDED, content=content)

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


def _require_remote_path(value: str) -> None:
    path = PurePosixPath(value)
    if "\x00" in value or not path.is_absolute() or ".." in path.parts:
        raise ValueError("remote path must be an absolute normalized POSIX path")
