"""Validated inventory and service-topology boundary models."""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class EnvironmentRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    kind: str = Field(min_length=1)


class SSHInventorySettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    username: str = Field(min_length=1)
    identity_file: Path
    known_hosts_file: Path
    working_directory: str = Field(min_length=1, max_length=2048)
    connect_timeout_seconds: float = Field(gt=0)
    command_timeout_seconds: float = Field(gt=0)

    @field_validator("working_directory")
    @classmethod
    def require_absolute_working_directory(cls, value: str) -> str:
        if "\x00" in value or not PurePosixPath(value).is_absolute():
            raise ValueError("SSH working directory must be an absolute POSIX path")
        return value


class HostRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1)
    address: str = Field(min_length=1)
    network_address: str | None = Field(default=None, min_length=1)
    port: int = Field(ge=1, le=65535)
    role: str = Field(min_length=1)
    labels: tuple[str, ...] = ()


class ServiceInstance(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    host_id: str = Field(min_length=1)
    port: int = Field(ge=1, le=65535)


class ServiceRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1)
    instances: tuple[ServiceInstance, ...]
    depends_on: tuple[str, ...] = ()
    config_path: str | None = Field(default=None, min_length=1)
    config_summary_keys: tuple[str, ...] = ()
    log_path: str | None = Field(default=None, min_length=1)
    process_pattern: str | None = Field(default=None, min_length=1)

    @field_validator("config_summary_keys")
    @classmethod
    def reject_sensitive_summary_keys(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        sensitive_fragments = ("password", "secret", "token", "credential", "cookie")
        if any(
            fragment in key.lower()
            for key in value
            for fragment in sensitive_fragments
        ):
            raise ValueError("configuration summary keys cannot select secrets")
        if len(value) != len(set(value)):
            raise ValueError("configuration summary keys must be unique")
        return value


class Inventory(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = Field(ge=1)
    environment: EnvironmentRecord
    ssh: SSHInventorySettings
    hosts: tuple[HostRecord, ...]
    services: tuple[ServiceRecord, ...]

    @model_validator(mode="after")
    def validate_references(self) -> Inventory:
        host_ids = tuple(host.id for host in self.hosts)
        service_ids = tuple(service.id for service in self.services)
        if len(host_ids) != len(set(host_ids)):
            raise ValueError("inventory host IDs must be unique")
        if len(service_ids) != len(set(service_ids)):
            raise ValueError("inventory service IDs must be unique")
        known_hosts = set(host_ids)
        known_services = set(service_ids)
        for service in self.services:
            if not service.instances:
                raise ValueError(f"service has no instances: {service.id}")
            for instance in service.instances:
                if instance.host_id not in known_hosts:
                    raise ValueError(
                        f"service references unknown host: {instance.host_id}"
                    )
            unknown_dependencies = set(service.depends_on) - known_services
            if unknown_dependencies:
                raise ValueError(
                    f"service references unknown dependency: {sorted(unknown_dependencies)[0]}"
                )
            if service.id in service.depends_on:
                raise ValueError("service cannot depend on itself")
        return self
