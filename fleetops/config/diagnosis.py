"""Filesystem and Inventory settings for the diagnosis application."""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class DiagnosisSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FLEETOPS_DIAGNOSIS_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    inventory_path: Path = Path("infra/demo/inventory/demo.yaml")
    evidence_root: Path = Path("evidence")
    audit_path: Path = Path("audit/audit.jsonl")
    trace_path: Path = Path("trace/runtime.jsonl")
    trace_enabled: bool = True
