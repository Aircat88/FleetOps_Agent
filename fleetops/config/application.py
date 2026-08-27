"""Filesystem and Inventory settings for the FleetOps application."""

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from fleetops.application.services.skill_service import SkillLimits


_REPO_ROOT = Path(__file__).resolve().parents[2]
# `workspace_root` is only the fallback when a Session does not choose its own.
_DEFAULT_WORKSPACE_ROOT = _REPO_ROOT / "workspace"
# Data root is authoritative local state and is not selected per Session.
_DEFAULT_DATA_ROOT = _REPO_ROOT / "fleetops-data"


class EnvironmentProfile(BaseModel):
    """Trusted environment values frozen before product assembly."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    environment_id: str = Field(min_length=1)
    policy_path: Path
    workspace_root: Path


class FleetOpsSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FLEETOPS_APP_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    agent_config_path: Path = Path("config/agents/fleetops.yaml")
    plugin_config_path: Path = Path("config/plugins/fleetops.yaml")
    policy_path: Path = Path("config/policies/demo.yaml")
    deny_patterns_path: Path = Path("config/policies/deny_patterns.yaml")
    workspace_root: Path = _DEFAULT_WORKSPACE_ROOT
    app_data_root: Path = _DEFAULT_DATA_ROOT
    skills_root: Path | None = None
    session_db_path: Path | None = None
    artifact_root: Path | None = None
    attachment_root: Path | None = None
    secure_credential_root: Path | None = None
    audit_path: Path | None = None
    trace_path: Path | None = None
    trace_enabled: bool = True
    local_observe_window_ms: int = Field(default=8_000, gt=0)
    local_global_timeout_ms: int = Field(default=300_000, gt=0)
    local_pending_output_limit_chars: int = Field(default=256_000, gt=0)
    local_tail_output_limit_chars: int = Field(default=1_000_000, gt=0)
    local_doom_loop_threshold: int = Field(default=8, gt=0)
    local_termination_grace_ms: int = Field(default=3_000, gt=0)
    session_expiry_scan_seconds: float = Field(default=5.0, gt=0)

    @model_validator(mode="after")
    def _resolve_data_paths(self) -> "FleetOpsSettings":
        root = self.app_data_root.expanduser().resolve()
        self.session_db_path = self.session_db_path or root / "sessions.sqlite3"
        self.artifact_root = self.artifact_root or root / "artifacts"
        self.attachment_root = self.attachment_root or root / "attachments"
        self.secure_credential_root = self.secure_credential_root or root / "credentials"
        self.audit_path = self.audit_path or root / "audit" / "audit.jsonl"
        self.trace_path = self.trace_path or root / "trace" / "runtime.jsonl"
        self.skills_root = self.skills_root or root / "skills"
        return self


class AttachmentSettings(BaseSettings):
    """Server-side limits for the managed attachment ingress.

    These values deliberately have no WebUI control.  The Gateway is the
    authority for size, count and staging lifetime checks.
    """

    model_config = SettingsConfigDict(
        env_prefix="FLEETOPS_ATTACHMENTS_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    max_count: int = Field(default=4, gt=0, le=16)
    max_file_bytes: int = Field(default=20 * 1024 * 1024, gt=0)
    max_total_bytes: int = Field(default=40 * 1024 * 1024, gt=0)
    staging_ttl_seconds: int = Field(default=24 * 60 * 60, gt=0)
    max_filename_chars: int = Field(default=255, gt=0, le=1024)
    chunk_bytes: int = Field(default=64 * 1024, gt=0, le=1024 * 1024)


class KnowledgeEmbeddingSettings(BaseSettings):
    """Provider credentials owned by the Knowledge plugin boundary."""

    model_config = SettingsConfigDict(
        env_prefix="FLEETOPS_KNOWLEDGE_EMBEDDING_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    model: str = Field(default="text-embedding-ada-002", min_length=1, max_length=256)
    base_url: str = Field(default="https://api.openai.com/v1", min_length=4, max_length=2048)
    api_key: SecretStr = SecretStr("")
    timeout_seconds: float = Field(default=10.0, gt=0, le=60)

    @field_validator("base_url")
    @classmethod
    def _embedding_root(cls, value: str) -> str:
        clean = value.rstrip("/")
        if not clean.endswith("/v1"):
            raise ValueError("Knowledge embedding base_url must end with /v1")
        return clean


class SkillSettings(BaseSettings):
    """Fixed server-side Skill import limits; they intentionally have no UI control."""

    model_config = SettingsConfigDict(
        env_prefix="FLEETOPS_SKILLS_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    max_archive_bytes: int = Field(default=128 * 1024 * 1024, gt=0)
    max_file_count: int = Field(default=10_000, gt=0)
    max_file_bytes: int = Field(default=512 * 1024 * 1024, gt=0)
    max_total_bytes: int = Field(default=512 * 1024 * 1024, gt=0)
    max_skill_markdown_bytes: int = Field(default=1024 * 1024, gt=0)
    staging_ttl_seconds: int = Field(default=1_800, gt=0)

    def limits(self) -> SkillLimits:
        return SkillLimits(**self.model_dump())
