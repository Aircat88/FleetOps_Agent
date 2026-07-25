"""Validated explicit Tool allowlist for the FleetOps Agent."""

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator
import yaml

from fleetops.tools.core.types import validate_tool_name


class AgentToolConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = Field(ge=1, le=1)
    agent_id: str
    tools: tuple[str, ...]

    @field_validator("agent_id")
    @classmethod
    def fleetops_only(cls, value: str) -> str:
        if value != "fleetops":
            raise ValueError("agent_id must be fleetops")
        return value

    @field_validator("tools")
    @classmethod
    def valid_unique_names(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("Tool names must be unique")
        if not value:
            raise ValueError("At least one Tool must be enabled")
        for name in value:
            validate_tool_name(name)
        return value


def load_agent_tool_config(path: Path) -> AgentToolConfig:
    with path.open("r", encoding="utf-8") as stream:
        payload = yaml.safe_load(stream)
    if not isinstance(payload, dict):
        raise ValueError("Agent Tool config must contain an object")
    return AgentToolConfig.model_validate(payload)
