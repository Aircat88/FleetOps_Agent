"""Schemas for model-selectable Inventory queries."""

from pydantic import BaseModel, ConfigDict, Field


class ListHostsInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ListServicesInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class GetServiceTopologyInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    service_id: str = Field(
        min_length=1,
        max_length=128,
        description="Exact service ID returned by inventory.list_services",
    )


class InventoryHost(BaseModel):
    id: str
    role: str
    labels: tuple[str, ...]


class ListHostsOutput(BaseModel):
    environment_id: str
    hosts: tuple[InventoryHost, ...]


class InventoryService(BaseModel):
    id: str
    host_ids: tuple[str, ...]
    depends_on: tuple[str, ...]


class ListServicesOutput(BaseModel):
    environment_id: str
    services: tuple[InventoryService, ...]


class ServiceTopologyOutput(BaseModel):
    environment_id: str
    service: InventoryService
    dependency_host_ids: tuple[str, ...]

