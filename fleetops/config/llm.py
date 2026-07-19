"""DeepSeek Chat Completions settings."""

from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class LLMSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FLEETOPS_LLM_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    provider: Literal["deepseek_chat_completions"] = "deepseek_chat_completions"
    model: str = "deepseek-v4-pro"
    api_key: SecretStr
    base_url: str
    timeout_seconds: float = Field(default=60.0, gt=0)
    tool_calling: bool
    provider_structured_output: bool = False
    streaming: bool = False
    context_window_tokens: int | None = Field(default=None, gt=0)

    @field_validator("model")
    @classmethod
    def validate_model(cls, value: str) -> str:
        if value != "deepseek-v4-pro":
            raise ValueError("Phase 0 model must be deepseek-v4-pro")
        return value

    @field_validator("api_key")
    @classmethod
    def validate_api_key(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("api_key must not be empty")
        return value

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("base_url must not be empty")
        return value
