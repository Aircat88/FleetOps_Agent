"""Fail-closed policy for the read-only diagnosis application."""

from pydantic import BaseModel

from fleetops.agent_runtime.tools.types import ToolDefinition
from fleetops.application.ports.policy import (
    PolicyDecision,
    PolicyDisposition,
)


class ReadOnlyDiagnosisPolicy:
    version = "read-only-diagnosis-v1"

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
                safe_reason="Environment is not allowed by the diagnosis policy",
            )
        if not definition.read_only:
            return PolicyDecision(
                disposition=PolicyDisposition.DENY,
                reason_code="write_disabled",
                safe_reason="Write tools are disabled for read-only diagnosis",
            )
        return PolicyDecision(
            disposition=PolicyDisposition.ALLOW,
            reason_code="read_only_diagnosis",
            safe_reason="Registered read-only tool is allowed",
        )
