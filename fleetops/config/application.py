"""Filesystem and Inventory settings for the FleetOps application."""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class FleetOpsSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FLEETOPS_APP_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    inventory_path: Path = Path("infra/demo/inventory/demo.yaml")
    agent_config_path: Path = Path("config/agents/fleetops.yaml")
    policy_path: Path = Path("config/policies/demo.yaml")
    deny_patterns_path: Path = Path("config/policies/deny_patterns.yaml")
    workspace_root: Path = Path(r"D:\CodexWorkSpace\fleetops_workspace")
    evidence_root: Path = Path("evidence")
    audit_path: Path = Path("audit/audit.jsonl")
    trace_path: Path = Path("trace/runtime.jsonl")
    trace_enabled: bool = True
