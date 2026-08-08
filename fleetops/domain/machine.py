"""Non-secret machine configuration and credential references."""

from __future__ import annotations

from pathlib import PurePosixPath

from pydantic import BaseModel, ConfigDict, Field, field_validator


class CredentialRef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    ref: str = Field(min_length=1, max_length=256)
    version: int = Field(ge=1)


class MachineRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    id: str = Field(min_length=1, max_length=128)
    address: str = Field(min_length=1, max_length=512)
    network_address: str | None = Field(default=None, min_length=1, max_length=512)
    port: int = Field(default=22, ge=1, le=65535)
    username: str = Field(min_length=1, max_length=256)
    credential_ref: CredentialRef
    working_directory: str = Field(min_length=1, max_length=2048)
    connect_timeout_seconds: float = Field(default=10, gt=0, le=300)
    command_timeout_seconds: float = Field(default=30, gt=0, le=3600)
    role: str = Field(min_length=1, max_length=256)
    labels: tuple[str, ...] = ()
    config_revision: int = Field(default=1, ge=1)

    @field_validator("working_directory")
    @classmethod
    def absolute_posix_path(cls, value: str) -> str:
        if "\x00" in value or not PurePosixPath(value).is_absolute():
            raise ValueError("machine working_directory must be an absolute POSIX path")
        return value

    def safe_summary(self) -> dict[str, object]:
        return {
            "machine_id": self.id,
            "address": self.address,
            "port": self.port,
            "username": self.username,
            "role": self.role,
            "labels": self.labels,
            "config_revision": self.config_revision,
            "credential_version": self.credential_ref.version,
            "server_identity_verified": False,
        }

