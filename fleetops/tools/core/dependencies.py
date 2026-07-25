"""Read-only dependencies available to Tool factories."""

from dataclasses import dataclass

from fleetops.application.ports.remote_access import RemoteAccess
from fleetops.application.services.inventory_service import InventoryService


@dataclass(frozen=True, slots=True)
class ToolDependencies:
    inventory: InventoryService
    remote_access: RemoteAccess
