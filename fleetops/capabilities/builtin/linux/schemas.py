"""Pydantic schemas for the Linux read-only capabilities."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class TargetedInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    target_ids: tuple[str, ...] = Field(
        min_length=1,
        max_length=32,
        description=(
            "Exact host IDs returned by Inventory; never use IP addresses or "
            "invented host names"
        ),
    )


class ServiceInput(TargetedInput):
    service_id: str = Field(
        min_length=1,
        max_length=128,
        description="Exact service ID returned by Inventory",
    )


class RecentLogsInput(ServiceInput):
    lines: int = Field(
        default=100,
        ge=1,
        le=500,
        description="Number of most recent managed log lines to read per host",
    )


class ConnectivityInput(TargetedInput):
    destination_service_id: str = Field(
        min_length=1,
        max_length=128,
        description="Exact destination service ID returned by Inventory",
    )


class HostSnapshot(BaseModel):
    host_id: str
    load_1m: float
    memory_total_kb: int
    memory_available_kb: int
    root_total_kb: int
    root_available_kb: int
    uptime_seconds: float


class HostSnapshotOutput(BaseModel):
    results: tuple[HostSnapshot, ...]


class ServiceStatus(BaseModel):
    host_id: str
    service_id: str
    running: bool
    matching_processes: tuple[str, ...]
    probe_kind: str = "process"


class ServiceStatusOutput(BaseModel):
    results: tuple[ServiceStatus, ...]


class LogTail(BaseModel):
    host_id: str
    service_id: str
    content: str
    lines_requested: int


class RecentLogsOutput(BaseModel):
    results: tuple[LogTail, ...]


class PortStatus(BaseModel):
    host_id: str
    service_id: str
    port: int
    listening: bool


class PortStatusOutput(BaseModel):
    results: tuple[PortStatus, ...]


class ConnectivityStatus(BaseModel):
    source_host_id: str
    destination_host_id: str
    destination_service_id: str
    port: int
    reachable: bool


class ConnectivityOutput(BaseModel):
    results: tuple[ConnectivityStatus, ...]


class ConfigSummary(BaseModel):
    host_id: str
    service_id: str
    path: str
    sha256: str = Field(min_length=64, max_length=64)
    values: dict[str, str]


class ConfigSummaryOutput(BaseModel):
    results: tuple[ConfigSummary, ...]


class ConfigComparisonOutput(BaseModel):
    service_id: str
    consistent: bool
    digests_by_host: dict[str, str]
