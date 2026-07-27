"""Runtime budget and concurrency settings."""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from fleetops.agent_runtime.budgets import BudgetLimits


class RuntimeSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FLEETOPS_RUNTIME_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    max_steps: int = Field(default=64, gt=0)
    max_llm_calls: int = Field(default=64, gt=0)
    max_tool_calls: int = Field(default=30, gt=0)
    max_wall_seconds: float = Field(default=120.0, gt=0)
    max_tokens: int | None = Field(default=None, gt=0)
    max_concurrent_tools: int = Field(default=5, gt=0)
    max_concurrent_hosts: int = Field(default=8, gt=0)

    def to_budget_limits(self) -> BudgetLimits:
        return BudgetLimits(
            max_steps=self.max_steps,
            max_llm_calls=self.max_llm_calls,
            max_tool_calls=self.max_tool_calls,
            max_wall_seconds=self.max_wall_seconds,
            max_tokens=self.max_tokens,
        )
