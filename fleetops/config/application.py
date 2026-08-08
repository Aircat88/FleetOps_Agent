"""Filesystem and Inventory settings for the FleetOps application."""

from pathlib import Path
import os

from pydantic import BaseModel, ConfigDict, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class EnvironmentProfile(BaseModel):
    """Trusted environment values frozen before product assembly."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    environment_id: str = Field(min_length=1)
    inventory_path: Path
    policy_path: Path
    workspace_root: Path


class FleetOpsSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FLEETOPS_APP_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    _default_data_root = Path(
        os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "share")
    ) / "FleetOps"

    inventory_path: Path = Path("infra/demo/inventory/demo.yaml")
    agent_config_path: Path = Path("config/agents/fleetops.yaml")
    policy_path: Path = Path("config/policies/demo.yaml")
    deny_patterns_path: Path = Path("config/policies/deny_patterns.yaml")
    workspace_root: Path = Path(r"D:\CodexWorkSpace\fleetops_workspace")
    app_data_root: Path = _default_data_root
    session_db_path: Path = _default_data_root / "sessions.sqlite3"
    artifact_root: Path = _default_data_root / "artifacts"
    machine_config_path: Path = _default_data_root / "machines.yaml"
    credential_store_path: Path = _default_data_root / "credentials.json"
    audit_path: Path = _default_data_root / "audit" / "audit.jsonl"
    trace_path: Path = _default_data_root / "trace" / "runtime.jsonl"
    trace_enabled: bool = True
    local_observe_window_ms: int = Field(default=8_000, gt=0)
    local_global_timeout_ms: int = Field(default=300_000, gt=0)
    local_pending_output_limit_chars: int = Field(default=256_000, gt=0)
    local_tail_output_limit_chars: int = Field(default=1_000_000, gt=0)
    local_doom_loop_threshold: int = Field(default=8, gt=0)
    local_termination_grace_ms: int = Field(default=3_000, gt=0)
    session_expiry_scan_seconds: float = Field(default=5.0, gt=0)
