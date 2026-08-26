"""Frozen Phase 10 contracts for managed Linux SSH assets and server scopes.

These models define the request and response boundary before persistence and
transport are introduced in Batch 10.1A.  CredentialSubmission is write-only;
all other DTOs are safe to return through the Gateway or use in an audit-safe
projection.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from pathlib import PurePosixPath

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

from fleetops.application.ports.credential_store import CredentialKind


class ManagedHostStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


class HostReachability(StrEnum):
    UNKNOWN = "unknown"
    CHECKING = "checking"
    REACHABLE = "reachable"
    UNREACHABLE = "unreachable"


class HostKeyStatus(StrEnum):
    UNTRUSTED = "untrusted"
    TRUSTED = "trusted"
    MISMATCH = "mismatch"


class ScopeSourceKind(StrEnum):
    HOST = "host"
    GROUP = "group"


class Phase10ApiErrorCode(StrEnum):
    STALE_REVISION = "stale_revision"
    HOST_NOT_FOUND = "managed_host_not_found"
    HOST_ARCHIVED = "managed_host_archived"
    HOST_KEY_UNTRUSTED = "host_key_untrusted"
    HOST_KEY_MISMATCH = "host_key_mismatch"
    AUTHENTICATION_FAILED = "authentication_failed"
    CONNECTION_TIMEOUT = "connection_timeout"
    CONNECTION_REFUSED = "connection_refused"
    TRANSPORT_FAILED = "transport_failed"
    PROJECT_SCOPE_DENIED = "project_server_scope_denied"
    SESSION_SCOPE_DENIED = "session_server_scope_denied"


class CredentialSubmission(BaseModel):
    """Write-only secret input. Never use this as a response or event DTO."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: CredentialKind
    secret: SecretStr
    private_key_passphrase: SecretStr | None = None

    @model_validator(mode="after")
    def _require_non_empty_secrets(self) -> "CredentialSubmission":
        if not self.secret.get_secret_value():
            raise ValueError("credential secret must not be blank")
        if (
            self.private_key_passphrase is not None
            and not self.private_key_passphrase.get_secret_value()
        ):
            raise ValueError("private key passphrase must not be blank")
        return self


class HostKeyFingerprint(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    algorithm: str = Field(min_length=1, max_length=64)
    fingerprint: str = Field(min_length=1, max_length=512)

    @field_validator("algorithm", "fingerprint")
    @classmethod
    def _reject_control_characters(cls, value: str) -> str:
        if any(character.isspace() or ord(character) < 32 for character in value):
            raise ValueError("host key values cannot contain whitespace or control characters")
        return value


class ManagedHostConfiguration(BaseModel):
    """Non-secret server configuration shared by create and update requests."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    display_name: str = Field(min_length=1, max_length=128)
    address: str = Field(min_length=1, max_length=255)
    port: int = Field(default=22, ge=1, le=65535)
    username: str = Field(min_length=1, max_length=256)
    working_directory: str = Field(min_length=1, max_length=2048)
    role: str | None = Field(default=None, min_length=1, max_length=256)
    labels: tuple[str, ...] = Field(default=(), max_length=32)
    connect_timeout_seconds: float = Field(default=10, gt=0, le=300)
    command_timeout_seconds: float = Field(default=30, gt=0, le=3600)
    @field_validator("address")
    @classmethod
    def _require_bare_host_or_address(cls, value: str) -> str:
        if (
            "://" in value
            or "@" in value
            or any(character.isspace() or ord(character) < 32 for character in value)
        ):
            raise ValueError("address must be a bare host name or IP address")
        return value

    @field_validator("working_directory")
    @classmethod
    def _require_absolute_posix_directory(cls, value: str) -> str:
        path = PurePosixPath(value)
        if "\x00" in value or not path.is_absolute() or ".." in path.parts:
            raise ValueError("working_directory must be an absolute normalized POSIX path")
        return value

    @field_validator("labels")
    @classmethod
    def _require_unique_labels(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(value) != len(set(value)):
            raise ValueError("labels must be unique")
        return value


class ManagedHostCreateRequest(ManagedHostConfiguration):
    """Dedicated create request. The credential cannot be returned after submission."""

    credential: CredentialSubmission


class ManagedHostUpdateRequest(ManagedHostConfiguration):
    """Replace editable metadata and optionally rotate the write-only credential."""

    expected_revision: int = Field(ge=1)
    credential: CredentialSubmission | None = None


class ManagedHostSummary(BaseModel):
    """Safe asset DTO; intentionally excludes credentials and SSH key material."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    machine_id: str = Field(min_length=1, max_length=128)
    display_name: str = Field(min_length=1, max_length=128)
    address: str = Field(min_length=1, max_length=255)
    port: int = Field(ge=1, le=65535)
    username: str = Field(min_length=1, max_length=256)
    working_directory: str = Field(min_length=1, max_length=2048)
    role: str | None = None
    labels: tuple[str, ...] = ()
    connect_timeout_seconds: float = Field(default=10, gt=0, le=300)
    command_timeout_seconds: float = Field(default=30, gt=0, le=3600)
    status: ManagedHostStatus
    revision: int = Field(ge=1)
    credential_configured: bool
    host_key_status: HostKeyStatus
    reachability: HostReachability
    last_checked_at: datetime | None = None
    safe_error_code: Phase10ApiErrorCode | None = None


class HostConnectionTestResult(BaseModel):
    """Safe output from the fixed connection probe; it never exposes credentials."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    machine_id: str = Field(min_length=1, max_length=128)
    reachability: HostReachability
    checked_at: datetime
    latency_ms: int | None = Field(default=None, ge=0)
    host_key_status: HostKeyStatus
    observed_host_key: HostKeyFingerprint | None = None
    safe_error_code: Phase10ApiErrorCode | None = None


class HostGroupCreateRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    display_name: str = Field(min_length=1, max_length=128)
    machine_ids: tuple[str, ...]

    @field_validator("machine_ids")
    @classmethod
    def _require_unique_members(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not item.strip() for item in value) or len(value) != len(set(value)):
            raise ValueError("host group members must be non-blank and unique")
        return value


class HostGroupUpdateRequest(HostGroupCreateRequest):
    expected_revision: int = Field(ge=1)


class HostGroupDeleteRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    expected_revision: int = Field(ge=1)
    preserve_project_snapshots: bool = True


class HostGroupSummary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    group_id: str = Field(min_length=1, max_length=128)
    display_name: str = Field(min_length=1, max_length=128)
    member_count: int = Field(ge=0)
    project_reference_count: int = Field(ge=0)
    revision: int = Field(ge=1)
    updated_at: datetime


class RemoteScopeMachineSummary(BaseModel):
    """The restricted server fact injected into Agent context for one Session."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    machine_id: str = Field(min_length=1, max_length=128)
    display_name: str = Field(min_length=1, max_length=128)
    role: str | None = None
    labels: tuple[str, ...] = ()
    group_names: tuple[str, ...] = ()
    host_key_status: HostKeyStatus
    reachability: HostReachability


class HostKeyTrustRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    expected_revision: int = Field(ge=1)
    fingerprint: HostKeyFingerprint


class ProjectServerScopeSource(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: ScopeSourceKind
    source_id: str = Field(min_length=1, max_length=128)
    source_revision: int = Field(ge=1)


class ProjectServerScopeUpdateRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    expected_revision: int = Field(ge=1)
    sources: tuple[ProjectServerScopeSource, ...]

    @field_validator("sources")
    @classmethod
    def _require_unique_sources(
        cls, value: tuple[ProjectServerScopeSource, ...]
    ) -> tuple[ProjectServerScopeSource, ...]:
        identities = tuple((item.kind, item.source_id) for item in value)
        if len(identities) != len(set(identities)):
            raise ValueError("project server scope sources must be unique")
        return value


class ProjectServerScopeSyncRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    expected_revision: int = Field(ge=1)


class ProjectServerScopeSyncPreview(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    revision: int = Field(ge=1)
    sources: tuple[ProjectServerScopeSource, ...]
    added_machine_ids: tuple[str, ...]
    removed_machine_ids: tuple[str, ...]


class SessionServerScopeUpdateRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    expected_revision: int = Field(ge=1)
    enabled_machine_ids: tuple[str, ...]

    @field_validator("enabled_machine_ids")
    @classmethod
    def _require_unique_machine_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not item.strip() for item in value) or len(value) != len(set(value)):
            raise ValueError("enabled machine IDs must be non-blank and unique")
        return value


class ServerScopeSnapshot(BaseModel):
    """Safe response for Project and Session scope reads."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    revision: int = Field(ge=1)
    source_project_scope_revision: int | None = Field(default=None, ge=1)
    machine_ids: tuple[str, ...]
    machines: tuple[RemoteScopeMachineSummary, ...]


class LegacyRuntimeRemoval(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    legacy_runtime: str
    replacement: str
    removal_policy: str = "delete_without_fallback"


PHASE10_LEGACY_RUNTIME_REMOVALS: tuple[LegacyRuntimeRemoval, ...] = (
    LegacyRuntimeRemoval(
        legacy_runtime="YamlInventoryRepository / InventoryService",
        replacement="ManagedHostDirectory / ManagedHostService",
    ),
    LegacyRuntimeRemoval(
        legacy_runtime="MachineRecord",
        replacement="ManagedHostRecord",
    ),
    LegacyRuntimeRemoval(
        legacy_runtime="fleetops_get_environment_context",
        replacement="RemoteScopeContext injected per Run",
    ),
    LegacyRuntimeRemoval(
        legacy_runtime="Session.machine_scope / session.controls.machine_scope",
        replacement="SessionServerScope / server_scope API and event",
    ),
    LegacyRuntimeRemoval(
        legacy_runtime="FileCredentialStore / credentials.json",
        replacement="Windows SecureCredentialStore",
    ),
    LegacyRuntimeRemoval(
        legacy_runtime="known_hosts=None product connection",
        replacement="pinned ManagedHost host key",
    ),
)
