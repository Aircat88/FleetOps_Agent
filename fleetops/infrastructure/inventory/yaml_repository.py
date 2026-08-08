"""Safe YAML inventory loader."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from fleetops.domain.inventory import Inventory


class YamlInventoryRepository:
    def __init__(self, path: Path, *, reference_root: Path | None = None) -> None:
        self._path = path.resolve()
        self._reference_root = (reference_root or Path.cwd()).resolve()

    def load(self) -> Inventory:
        with self._path.open("r", encoding="utf-8") as stream:
            raw: Any = yaml.safe_load(stream)
        if not isinstance(raw, dict):
            raise ValueError("inventory root must be a mapping")
        return Inventory.model_validate(raw)
