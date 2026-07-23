"""Mandatory product-level run summary audit."""

from datetime import datetime, timezone

from fleetops.agent_runtime.run_context import RunContext
from fleetops.application.ports.audit import AuditPort, RunAuditRecord


class RunAuditService:
    def __init__(self, audit: AuditPort) -> None:
        self._audit = audit

    async def record(
        self,
        run: RunContext,
        *,
        evidence_refs: tuple[str, ...],
        status: str,
        response_status: str | None,
        error_code: str | None,
    ) -> None:
        spec = run.spec
        await self._audit.append(
            RunAuditRecord(
                occurred_at=datetime.now(timezone.utc),
                run_id=run.run_id,
                actor_id=run.actor_id,
                environment_id=spec.environment_id,
                model_id=spec.model_id,
                agent_version=spec.agent_version,
                workflow_id=spec.workflow_id,
                workflow_version=spec.workflow_version,
                prompt_version=spec.prompt_version,
                policy_version=spec.policy_version,
                evidence_refs=evidence_refs,
                status=status,
                response_status=response_status,
                error_code=error_code,
            )
        )
