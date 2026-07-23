"""Diagnosis model-context limits."""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class ContextSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FLEETOPS_CONTEXT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    max_tokens: int = Field(default=6000, gt=256)
    max_evidence_tokens: int = Field(default=700, gt=64)
    max_packet_bytes: int = Field(default=16 * 1024, gt=256)
    max_packet_chars: int = Field(default=16 * 1024, gt=256)
