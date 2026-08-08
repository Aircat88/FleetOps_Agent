"""FleetOps model-context limits."""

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
    max_evidence_tokens: int = Field(default=4000, gt=64)
    max_packet_bytes: int = Field(default=16 * 1024, gt=256)
    max_packet_chars: int = Field(default=16 * 1024, gt=256)
    compaction_auto: bool = True
    compaction_buffer_tokens: int = Field(default=1024, ge=0)
    compaction_output_tokens: int = Field(default=4096, gt=0)
    preserve_recent_min_tokens: int = Field(default=2000, gt=0)
    preserve_recent_max_tokens: int = Field(default=8000, gt=0)
    compaction_tool_output_chars: int = Field(default=2000, gt=128)
    compaction_tail_turns: int = Field(default=2, gt=0)
    compaction_protected_tools: tuple[str, ...] = ("fleetops_present_plan",)
