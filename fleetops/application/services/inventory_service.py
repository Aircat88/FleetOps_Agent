"""Deterministic host, service, and topology queries."""

from __future__ import annotations

from pydantic import BaseModel

from fleetops.agent_runtime.run_context import RunContext
from fleetops.agent_runtime.tools.types import ToolDefinition, ToolTargetKind
from fleetops.application.ports.target_resolver import (
    TargetResolutionError,
    TargetResolver,
)
from fleetops.domain.inventory import HostRecord, Inventory, ServiceRecord


class InventoryService:
    def __init__(self, inventory: Inventory) -> None:
        self.inventory = inventory
        self._hosts = {host.id: host for host in inventory.hosts}
        self._services = {service.id: service for service in inventory.services}

    @property
    def environment_id(self) -> str:
        return self.inventory.environment.id

    def host(self, host_id: str) -> HostRecord:
        try:
            return self._hosts[host_id]
        except KeyError as exc:
            raise KeyError(f"unknown inventory host: {host_id}") from exc

    def service(self, service_id: str) -> ServiceRecord:
        try:
            return self._services[service_id]
        except KeyError as exc:
            raise KeyError(f"unknown inventory service: {service_id}") from exc

    def host_ids_for_service(self, service_id: str) -> tuple[str, ...]:
        service = self.service(service_id)
        return tuple(instance.host_id for instance in service.instances)

    def service_ids_for_host(self, host_id: str) -> tuple[str, ...]:
        self.host(host_id)
        return tuple(
            service.id
            for service in self.inventory.services
            if any(instance.host_id == host_id for instance in service.instances)
        )

    def dependency_service_ids(self, service_id: str) -> tuple[str, ...]:
        return self.service(service_id).depends_on

    def dependency_host_ids(self, service_id: str) -> tuple[str, ...]:
        result: list[str] = []
        for dependency in self.dependency_service_ids(service_id):
            result.extend(self.host_ids_for_service(dependency))
        return tuple(dict.fromkeys(result))

    def resolve_scope(
        self,
        *,
        environment_id: str,
        host_ids: tuple[str, ...] = (),
        service_ids: tuple[str, ...] = (),
    ) -> tuple[str, ...]:
        if environment_id != self.environment_id:
            raise ValueError("inventory environment does not match request")
        resolved: list[str] = []
        for host_id in host_ids:
            self.host(host_id)
            resolved.append(host_id)
        for service_id in service_ids:
            resolved.extend(self.host_ids_for_service(service_id))
        return tuple(dict.fromkeys(resolved))


class InventoryTargetResolver(TargetResolver):
    def __init__(self, inventory: InventoryService) -> None:
        self._inventory = inventory

    async def resolve(
        self,
        definition: ToolDefinition,
        validated_input: BaseModel,
        run: RunContext,
    ) -> tuple[str, ...]:
        if run.spec.environment_id != self._inventory.environment_id:
            raise TargetResolutionError("Tool environment is not in inventory")
        if definition.target_kind is ToolTargetKind.ENVIRONMENT:
            return (f"environment:{self._inventory.environment_id}",)
        payload = validated_input.model_dump()
        raw = payload.get("target_ids")
        if not isinstance(raw, (tuple, list)) or not raw:
            raise TargetResolutionError("Tool input has no stable target IDs")
        target_ids = tuple(str(item) for item in raw)
        try:
            for target_id in target_ids:
                self._inventory.host(target_id)
            service_id = payload.get("service_id")
            if isinstance(service_id, str):
                allowed = set(self._inventory.host_ids_for_service(service_id))
                if not set(target_ids) <= allowed:
                    raise TargetResolutionError(
                        "Tool targets do not host the requested service"
                    )
            destination_service_id = payload.get("destination_service_id")
            if isinstance(destination_service_id, str):
                self._inventory.service(destination_service_id)
        except TargetResolutionError:
            raise
        except KeyError as exc:
            raise TargetResolutionError(
                "Tool target or service is not in inventory"
            ) from exc
        return tuple(dict.fromkeys(target_ids))
