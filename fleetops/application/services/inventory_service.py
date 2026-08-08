"""Deterministic host, service, and topology queries."""

from __future__ import annotations

import hashlib
import json

from fleetops.application.ports.target_resolver import (
    TargetResolutionError,
    TargetResolutionRequest,
    TargetResolver,
)
from fleetops.domain.inventory import Inventory, ServiceRecord
from fleetops.domain.machine import MachineRecord
from fleetops.application.ports.remote_access import MachineConnectionSpec


class InventoryService:
    def __init__(self, inventory: Inventory) -> None:
        self.inventory = inventory
        self._hosts = {host.id: host for host in inventory.machines}
        self._services = {service.id: service for service in inventory.services}

    @property
    def environment_id(self) -> str:
        return self.inventory.environment.id

    @property
    def environment_kind(self) -> str:
        return self.inventory.environment.kind

    @property
    def snapshot_id(self) -> str:
        payload = json.dumps(
            self.inventory.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def host(self, host_id: str) -> MachineRecord:
        try:
            return self._hosts[host_id]
        except KeyError as exc:
            raise KeyError(f"unknown inventory host: {host_id}") from exc

    def connection_spec(self, host_id: str) -> MachineConnectionSpec:
        machine = self.host(host_id)
        return MachineConnectionSpec(
            machine_id=machine.id, address=machine.address, port=machine.port,
            username=machine.username, credential_ref=machine.credential_ref,
            config_revision=machine.config_revision,
            connect_timeout_seconds=machine.connect_timeout_seconds,
            command_timeout_seconds=machine.command_timeout_seconds,
            working_directory=machine.working_directory,
        )

    def safe_machine_summaries(self) -> tuple[dict[str, object], ...]:
        return tuple(machine.safe_summary() for machine in self.inventory.machines)

    def service(self, service_id: str) -> ServiceRecord:
        try:
            return self._services[service_id]
        except KeyError as exc:
            raise KeyError(f"unknown inventory service: {service_id}") from exc

    def host_ids_for_service(self, service_id: str) -> tuple[str, ...]:
        service = self.service(service_id)
        return tuple(instance.host_id for instance in service.instances)

    def validate_service_targets(
        self, service_id: str, target_ids: tuple[str, ...]
    ) -> None:
        allowed = set(self.host_ids_for_service(service_id))
        if not target_ids or not set(target_ids) <= allowed:
            raise ValueError("targets do not belong to the requested inventory service")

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
        request: TargetResolutionRequest,
    ) -> tuple[str, ...]:
        if request.environment_id != self._inventory.environment_id:
            raise TargetResolutionError("Tool environment is not in inventory")
        payload = request.validated_input.model_dump()
        raw = payload.get("target_ids")
        if not isinstance(raw, (tuple, list)) or not raw:
            raise TargetResolutionError("Tool input has no stable target IDs")
        target_ids = tuple(str(item) for item in raw)
        try:
            for target_id in target_ids:
                self._inventory.host(target_id)
        except KeyError as exc:
            raise TargetResolutionError(
                "Tool target is not in inventory"
            ) from exc
        return tuple(dict.fromkeys(target_ids))
