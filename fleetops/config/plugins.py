"""Validated static plugin configuration."""

from __future__ import annotations

from pathlib import Path
import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class PluginEnablement(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    plugin_id: str = Field(min_length=3, max_length=64)
    config: dict[str, object] = Field(default_factory=dict)


class PluginSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = Field(ge=1)
    plugins: tuple[PluginEnablement, ...] = ()

    @model_validator(mode="after")
    def require_unique_ids(self) -> "PluginSettings":
        ids = [item.plugin_id for item in self.plugins]
        if len(ids) != len(set(ids)):
            raise ValueError("plugin ids must be unique")
        return self


def load_plugin_settings(path: Path) -> PluginSettings:
    with Path(path).open("r", encoding="utf-8") as stream:
        value = yaml.safe_load(stream) or {}
    return PluginSettings.model_validate(value)
