"""Dynamic Tool policy decision contract."""

from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from fleetops.agent_runtime.tools.types import ToolDefinition


class PolicyDisposition(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    REQUIRE_APPROVAL = "require_approval"


class PolicyDecision(BaseModel):
    model_config = ConfigDict(frozen=True)

    disposition: PolicyDisposition
    reason_code: str = Field(min_length=1)
    safe_reason: str = Field(min_length=1)


class PolicyEvaluator(Protocol):
    @property
    def version(self) -> str: ...

    async def evaluate(
        self,
        actor_id: str,
        environment_id: str,
        definition: ToolDefinition,
        target_ids: tuple[str, ...],
        validated_input: BaseModel,
    ) -> PolicyDecision: ...

