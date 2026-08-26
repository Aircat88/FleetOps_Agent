"""AsyncSSH adapter with per-machine credentials and explicit identity risk."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import inspect
import time
import hashlib
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from uuid import uuid4
from typing import Any, Protocol

import asyncssh

from fleetops.application.ports.remote_access import (
    ControlledShellCommand,
    ControlledShellResult,
    DispatchStatus,
    EffectStatus,
    RemoteAccessError,
    RemoteCommand,
    RemoteCommandResult,
    RemoteFileResult,
    MachineConnectionSpec,
    RemoteFileEntry,
)
from fleetops.application.ports.credential_store import CredentialKind, CredentialStore
from fleetops.application.managed_host_contracts import HostKeyFingerprint


Connector = Callable[..., Awaitable[Any]]
HostKeyMismatchObserver = Callable[[str, HostKeyFingerprint], Awaitable[None]]


class HostDirectory(Protocol):
    def connection_spec(self, host_id: str) -> MachineConnectionSpec | Awaitable[MachineConnectionSpec]: ...


class _HostKeyClient(asyncssh.SSHClient):
    def __init__(
        self, expected: HostKeyFingerprint | None, *, accept_observed_key: bool = False
    ) -> None:
        self.expected = expected
        self.accept_observed_key = accept_observed_key
        self.observed_key: HostKeyFingerprint | None = None

    def validate_host_public_key(self, host: str, addr: str, port: int, key) -> bool:
        observed = HostKeyFingerprint(
            algorithm=key.get_algorithm(), fingerprint=key.get_fingerprint("sha256"),
        )
        self.observed_key = observed
        return self.accept_observed_key or observed == self.expected


class AsyncSSHRemoteAccess:
    def __init__(
        self,
        directory: HostDirectory,
        credentials: CredentialStore,
        *,
        max_concurrent_hosts: int,
        connector: Connector | None = None,
        clock: Callable[[], float] = time.monotonic,
        strict_host_keys: bool = True,
        on_host_key_mismatch: HostKeyMismatchObserver | None = None,
    ) -> None:
        if max_concurrent_hosts <= 0:
            raise ValueError("max_concurrent_hosts must be positive")
        if connector is None:
            connector = asyncssh.connect
        self._directory = directory
        self._credentials = credentials
        self._connector = connector
        self._clock = clock
        self._strict_host_keys = strict_host_keys
        self._on_host_key_mismatch = on_host_key_mismatch
        self._semaphore = asyncio.Semaphore(max_concurrent_hosts)
        self._connections: dict[str, tuple[int, Any]] = {}
        self._connection_locks: dict[str, asyncio.Lock] = {}
        self._file_locks: dict[tuple[str, str], asyncio.Lock] = {}

    async def run(
        self,
        host_id: str,
        command: RemoteCommand,
        *,
        timeout_seconds: float | None = None,
    ) -> RemoteCommandResult:
        async with self._semaphore:
            started = self._clock()
            connection, spec = await self._connection(host_id)
            timeout = timeout_seconds or spec.command_timeout_seconds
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
            connection, _ = await self._connection(host_id)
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

    async def _connection(self, host_id: str) -> tuple[Any, MachineConnectionSpec]:
        spec = await self._connection_spec(host_id)
        lock = self._connection_locks.setdefault(host_id, asyncio.Lock())
        async with lock:
            existing = self._connections.get(host_id)
            if (
                existing is not None
                and existing[0] == spec.config_revision
                and not existing[1].is_closed()
            ):
                return existing[1], spec
            if existing is not None:
                self._discard(host_id)
            credential = await self._credentials.resolve(spec.credential_ref)
            authentication = _ssh_authentication(credential)
            if spec.host_key is None and self._strict_host_keys:
                raise RemoteAccessError(
                    "ssh_host_key_untrusted", "SSH host identity is not trusted", retryable=False
                )
            client = _HostKeyClient(
                spec.host_key, accept_observed_key=spec.host_key is None and not self._strict_host_keys
            )
            try:
                connection = await self._connector(
                    spec.address,
                    port=spec.port,
                    username=spec.username,
                    known_hosts=(),
                    client_factory=lambda: client,
                    agent_path=None,
                    agent_forwarding=False,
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
            except asyncssh.HostKeyNotVerifiable as exc:
                if client.observed_key is not None and self._on_host_key_mismatch is not None:
                    await self._on_host_key_mismatch(host_id, client.observed_key)
                raise RemoteAccessError(
                    "ssh_host_key_mismatch", "SSH host identity does not match the trusted fingerprint",
                    retryable=False,
                ) from exc
            except Exception as exc:
                raise RemoteAccessError(
                    "ssh_connection_failed",
                    "SSH connection failed",
                    retryable=True,
                ) from exc
            self._connections[host_id] = (spec.config_revision, connection)
            return connection, spec

    async def probe(self, spec: MachineConnectionSpec) -> HostKeyFingerprint:
        """Read a fingerprint for explicit user verification without pooling a socket."""

        credential = await self._credentials.resolve(spec.credential_ref)
        authentication = _ssh_authentication(credential)
        client = _HostKeyClient(None, accept_observed_key=True)
        connection = None
        try:
            connection = await self._connector(
                spec.address, port=spec.port, username=spec.username, known_hosts=(),
                client_factory=lambda: client, agent_path=None, agent_forwarding=False,
                connect_timeout=spec.connect_timeout_seconds, **authentication,
            )
        except asyncio.CancelledError:
            raise
        except asyncssh.PermissionDenied as exc:
            raise RemoteAccessError(
                "ssh_authentication_failed", "SSH authentication failed", retryable=False
            ) from exc
        except Exception as exc:
            raise RemoteAccessError(
                "ssh_connection_failed", "SSH connection failed", retryable=True
            ) from exc
        finally:
            if connection is not None:
                connection.close()
                wait_closed = getattr(connection, "wait_closed", None)
                if wait_closed is not None:
                    await wait_closed()
        if client.observed_key is None:
            raise RemoteAccessError(
                "ssh_host_key_unavailable", "SSH server did not present a host identity", retryable=False
            )
        return client.observed_key

    async def _connection_spec(self, host_id: str) -> MachineConnectionSpec:
        value = self._directory.connection_spec(host_id)
        return await value if inspect.isawaitable(value) else value

    async def connection_spec(self, host_id: str) -> MachineConnectionSpec:
        """Expose only frozen connection metadata to scoped workspace resolution."""

        return await self._connection_spec(host_id)

    async def list_files(
        self, host_id: str, root_path: str, pattern: str, *, limit: int
    ) -> tuple[RemoteFileEntry, ...]:
        _require_remote_path(root_path)
        if not pattern or limit <= 0 or PurePosixPath(pattern).is_absolute() or ".." in PurePosixPath(pattern).parts:
            raise ValueError("remote workspace pattern is invalid")
        async with self._semaphore:
            try:
                connection, _ = await self._connection(host_id)
                async with connection.start_sftp_client() as sftp:
                    values: list[RemoteFileEntry] = []
                    root = await _require_workspace_root(sftp, root_path)

                    async def visit(directory: PurePosixPath) -> None:
                        async for entry in sftp.scandir(str(directory)):
                            if len(values) >= limit:
                                return
                            name = str(entry.filename)
                            if name in {".", ".."}:
                                continue
                            remote_path = directory / name
                            attributes = await sftp.lstat(str(remote_path))
                            if attributes.type == asyncssh.FILEXFER_TYPE_SYMLINK:
                                continue
                            relative = str(remote_path.relative_to(root))
                            is_directory = attributes.type == asyncssh.FILEXFER_TYPE_DIRECTORY
                            if _matches_workspace_pattern(relative, pattern):
                                values.append(RemoteFileEntry(
                                    path=str(remote_path),
                                    is_directory=is_directory,
                                    byte_count=None if is_directory else attributes.size,
                                ))
                            if is_directory:
                                await visit(remote_path)

                    await visit(root)
                    values.sort(key=lambda item: item.path)
                    return tuple(values)
            except asyncio.CancelledError:
                raise
            except RemoteAccessError:
                raise
            except Exception as exc:
                raise RemoteAccessError(
                    "remote_list_failed", "Remote directory listing failed", retryable=True,
                ) from exc

    async def read_file(
        self, host_id: str, root_path: str, remote_path: str, *, byte_limit: int
    ) -> RemoteFileResult:
        _require_remote_path(root_path)
        _require_remote_path(remote_path)
        if byte_limit <= 0:
            raise ValueError("remote byte limit must be positive")
        async with self._semaphore:
            try:
                connection, _ = await self._connection(host_id)
                async with connection.start_sftp_client() as sftp:
                    await _require_workspace_path(sftp, root_path, remote_path, allow_missing=False)
                    async with sftp.open(remote_path, "rb") as stream:
                        content = await stream.read(byte_limit + 1)
                if len(content) > byte_limit:
                    raise ValueError("remote workspace file exceeds byte limit")
            except asyncio.CancelledError:
                raise
            except (FileNotFoundError, asyncssh.SFTPNoSuchFile, asyncssh.SFTPNoSuchPath) as exc:
                raise RemoteAccessError(
                    "remote_file_not_found", "Remote file was not found", retryable=False,
                ) from exc
            except RemoteAccessError:
                raise
            except Exception as exc:
                raise RemoteAccessError(
                    "remote_file_read_failed", "Remote file read failed", retryable=True,
                ) from exc
        return RemoteFileResult(
            host_id, remote_path, len(content), hashlib.sha256(content).hexdigest(),
            DispatchStatus.ACKNOWLEDGED, EffectStatus.SUCCEEDED, content=content,
        )

    async def write_file(
        self,
        host_id: str,
        root_path: str,
        remote_path: str,
        content: bytes,
        *,
        expected_hash: str | None,
        require_absent: bool,
    ) -> RemoteFileResult:
        _require_remote_path(root_path)
        _require_remote_path(remote_path)
        if require_absent and expected_hash is not None:
            raise ValueError("conditional remote write cannot require both absence and a hash")
        digest = hashlib.sha256(content).hexdigest()
        lock = self._file_locks.setdefault((host_id, remote_path), asyncio.Lock())
        async with lock:
            async with self._semaphore:
                temporary = f"{remote_path}.fleetops-{uuid4().hex}.tmp"
                connection = None
                try:
                    connection, _ = await self._connection(host_id)
                    async with connection.start_sftp_client() as sftp:
                        await _require_workspace_path(
                            sftp, root_path, remote_path, allow_missing=True
                        )
                        before = await _sftp_read_if_exists(sftp, remote_path)
                        if require_absent and before is not None:
                            raise RemoteAccessError(
                                "remote_file_exists", "Remote destination already exists", retryable=False,
                            )
                        if expected_hash is not None and (
                            before is None or hashlib.sha256(before).hexdigest() != expected_hash
                        ):
                            raise RemoteAccessError(
                                "remote_file_conflict", "Remote file changed since it was read", retryable=False,
                            )
                        await sftp.makedirs(str(PurePosixPath(remote_path).parent), exist_ok=True)
                        async with sftp.open(temporary, "xb") as stream:
                            await stream.write(content)
                        await sftp.rename(temporary, remote_path)
                        committed = await _sftp_read_if_exists(sftp, remote_path)
                        if committed is None or hashlib.sha256(committed).hexdigest() != digest:
                            raise RemoteAccessError(
                                "remote_file_verify_failed", "Remote file write verification failed", retryable=False,
                            )
                except RemoteAccessError:
                    raise
                except asyncio.CancelledError:
                    return RemoteFileResult(
                        host_id, remote_path, len(content), digest, DispatchStatus.UNKNOWN,
                        EffectStatus.UNKNOWN, error_code="remote_file_write_cancelled_unknown",
                    )
                except Exception:
                    return RemoteFileResult(
                        host_id, remote_path, len(content), digest, DispatchStatus.UNKNOWN,
                        EffectStatus.UNKNOWN, error_code="remote_file_write_unknown",
                    )
                finally:
                    if connection is not None:
                        try:
                            async with connection.start_sftp_client() as cleanup_sftp:
                                await cleanup_sftp.remove(temporary)
                        except Exception:
                            pass
        return RemoteFileResult(
            host_id, remote_path, len(content), digest, DispatchStatus.ACKNOWLEDGED,
            EffectStatus.SUCCEEDED,
        )

    async def delete_file(
        self, host_id: str, root_path: str, remote_path: str, *, expected_hash: str
    ) -> RemoteFileResult:
        _require_remote_path(root_path)
        _require_remote_path(remote_path)
        lock = self._file_locks.setdefault((host_id, remote_path), asyncio.Lock())
        async with lock:
            async with self._semaphore:
                try:
                    connection, _ = await self._connection(host_id)
                    async with connection.start_sftp_client() as sftp:
                        await _require_workspace_path(sftp, root_path, remote_path, allow_missing=False)
                        before = await _sftp_read_if_exists(sftp, remote_path)
                        if before is None:
                            raise RemoteAccessError(
                                "remote_file_not_found", "Remote file was not found", retryable=False,
                            )
                        digest = hashlib.sha256(before).hexdigest()
                        if digest != expected_hash:
                            raise RemoteAccessError(
                                "remote_file_conflict", "Remote file changed since it was read", retryable=False,
                            )
                        await sftp.remove(remote_path)
                except RemoteAccessError:
                    raise
                except asyncio.CancelledError:
                    return RemoteFileResult(
                        host_id, remote_path, 0, expected_hash, DispatchStatus.UNKNOWN,
                        EffectStatus.UNKNOWN, error_code="remote_file_delete_cancelled_unknown",
                    )
                except Exception:
                    return RemoteFileResult(
                        host_id, remote_path, 0, expected_hash, DispatchStatus.UNKNOWN,
                        EffectStatus.UNKNOWN, error_code="remote_file_delete_unknown",
                    )
        return RemoteFileResult(
            host_id, remote_path, 0, expected_hash, DispatchStatus.ACKNOWLEDGED,
            EffectStatus.SUCCEEDED,
        )

    def _discard(self, host_id: str) -> None:
        entry = self._connections.pop(host_id, None)
        if entry is not None:
            entry[1].close()

    async def disconnect(self, host_id: str) -> None:
        self._discard(host_id)

    async def close(self) -> None:
        connections = tuple(connection for _, connection in self._connections.values())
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


async def _require_workspace_root(sftp, root_path: str) -> PurePosixPath:
    """Reject links so the configured remote root is a stable trust boundary."""

    root = PurePosixPath(root_path)
    attributes = await sftp.lstat(str(root))
    if attributes.type == asyncssh.FILEXFER_TYPE_SYMLINK:
        raise RemoteAccessError(
            "remote_workspace_root_symlink",
            "Remote workspace root cannot be a symbolic link",
            retryable=False,
        )
    if attributes.type != asyncssh.FILEXFER_TYPE_DIRECTORY:
        raise RemoteAccessError(
            "remote_workspace_root_not_directory",
            "Remote workspace root must be a directory",
            retryable=False,
        )
    canonical = PurePosixPath(str(await sftp.realpath(str(root))))
    if canonical != root:
        raise RemoteAccessError(
            "remote_workspace_root_changed",
            "Remote workspace root did not resolve to its configured directory",
            retryable=False,
        )
    return root


async def _require_workspace_path(
    sftp,
    root_path: str,
    remote_path: str,
    *,
    allow_missing: bool,
) -> None:
    """Ensure every existing path component remains inside the SFTP workspace."""

    root = await _require_workspace_root(sftp, root_path)
    candidate = PurePosixPath(remote_path)
    if candidate == root or root not in candidate.parents:
        raise RemoteAccessError(
            "remote_workspace_path_denied",
            "Remote path is outside the configured workspace root",
            retryable=False,
        )
    current = root
    for part in candidate.relative_to(root).parts:
        current /= part
        try:
            attributes = await sftp.lstat(str(current))
        except (FileNotFoundError, asyncssh.SFTPNoSuchFile, asyncssh.SFTPNoSuchPath):
            if allow_missing:
                return
            raise
        if attributes.type == asyncssh.FILEXFER_TYPE_SYMLINK:
            raise RemoteAccessError(
                "remote_workspace_symlink_denied",
                "Remote workspace operations cannot follow symbolic links",
                retryable=False,
            )


def _matches_workspace_pattern(relative_path: str, pattern: str) -> bool:
    if pattern in {"*", "**", "**/*"}:
        return True
    return fnmatchcase(relative_path, pattern) or PurePosixPath(relative_path).match(pattern)


async def _sftp_read_if_exists(sftp, path: str) -> bytes | None:
    try:
        async with sftp.open(path, "rb") as stream:
            return await stream.read()
    except (FileNotFoundError, asyncssh.SFTPNoSuchFile, asyncssh.SFTPNoSuchPath):
        return None


def _ssh_authentication(credential) -> dict[str, object]:
    if credential.kind is CredentialKind.PASSWORD:
        return {"password": credential.reveal()}
    secret = credential.reveal()
    passphrase = credential.passphrase()
    if "-----BEGIN " in secret:
        return {"client_keys": [asyncssh.import_private_key(secret, passphrase=passphrase)]}
    return {"client_keys": [secret], "passphrase": passphrase}
