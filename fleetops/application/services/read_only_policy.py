"""Phase 1 fail-closed read-only policy."""

from pydantic import BaseModel

from fleetops.agent_runtime.tools.types import ToolDefinition
from fleetops.application.ports.policy import (
    PolicyDecision,
    PolicyDisposition,
)


class Phase1ReadOnlyPolicy:
    version = "phase1-readonly-v1"

    def __init__(self, environment_id: str) -> None:
        self._environment_id = environment_id

    async def evaluate(
        self,
        actor_id: str,
        environment_id: str,
        definition: ToolDefinition,
        target_ids: tuple[str, ...],
        validated_input: BaseModel,
    ) -> PolicyDecision:
        del actor_id, target_ids, validated_input
        if environment_id != self._environment_id:
            return PolicyDecision(
                disposition=PolicyDisposition.DENY,
                reason_code="environment_denied",
                safe_reason="Environment is not allowed by the Phase 1 policy",
            )
        if not definition.read_only:
            return PolicyDecision(
                disposition=PolicyDisposition.DENY,
                reason_code="write_disabled",
                safe_reason="Write tools are disabled in Phase 1",
            )
        return PolicyDecision(
            disposition=PolicyDisposition.ALLOW,
            reason_code="phase1_read_only",
            safe_reason="Registered read-only tool is allowed",
        )
