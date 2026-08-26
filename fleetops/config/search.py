"""Settings for FleetOps' one configured public Search provider."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class SearchSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FLEETOPS_SEARCH_", env_file=".env", env_file_encoding="utf-8", extra="ignore",
    )

    provider: Literal["disabled", "brave"] = "disabled"
    credential_ref: str | None = None
    credential_version: int = Field(default=1, ge=1)
    endpoint: str = "https://api.search.brave.com/res/v1/web/search"
    timeout_seconds: float = Field(default=15, gt=0, le=60)
    max_results: int = Field(default=8, ge=1, le=20)

    @model_validator(mode="after")
    def require_credential_for_enabled_provider(self) -> "SearchSettings":
        if self.provider != "disabled" and not self.credential_ref:
            raise ValueError("enabled Search provider requires FLEETOPS_SEARCH_CREDENTIAL_REF")
        return self
