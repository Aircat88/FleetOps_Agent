"""Inventory loading boundary."""

from typing import Protocol

from fleetops.domain.inventory import Inventory


class InventoryRepository(Protocol):
    def load(self) -> Inventory: ...
