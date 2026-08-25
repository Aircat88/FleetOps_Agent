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
    compaction_trigger_percent: int = Field(default=80, ge=1, le=100)
    compaction_buffer_tokens: int = Field(default=1024, ge=0)
    auto_compact_buffer_tokens: int = Field(default=13_000, ge=0)
    manual_blocking_buffer_tokens: int = Field(default=3_000, ge=0)
    compaction_summary_reserve_tokens: int = Field(default=20_000, gt=0)
    compaction_output_tokens: int = Field(default=4096, gt=0)
    preserve_recent_min_tokens: int = Field(default=2000, gt=0)
    preserve_recent_max_tokens: int = Field(default=8000, gt=0)
    compaction_tool_output_chars: int = Field(default=2000, gt=128)
    compaction_tail_turns: int = Field(default=2, gt=0)
    working_summary_enabled: bool = True
    working_summary_start_tokens: int = Field(default=10_000, gt=0)
    working_summary_update_delta_tokens: int = Field(default=5_000, gt=0)
    working_summary_minimum_tool_calls: int = Field(default=3, ge=0)
    working_summary_output_tokens: int = Field(default=4_000, gt=0)
    working_summary_input_tokens: int = Field(default=20_000, gt=0)
