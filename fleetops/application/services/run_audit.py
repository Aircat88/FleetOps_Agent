"""Mandatory product-level run summary audit."""

from dataclasses import dataclass
from datetime import datetime, timezone

from fleetops.application.ports.audit import AuditPort, RunAuditRecord


@dataclass(frozen=True, slots=True)
class RunAuditContext:
    run_id: str
    session_id: str | None
    session_revision: int | None
    project_id: str | None
    actor_id: str
    environment_id: str
    model_id: str
    agent_version: str
    workflow_id: str
    workflow_version: str
    prompt_version: str
    policy_version: str


class RunAuditService:
    def __init__(self, audit: AuditPort) -> None:
        self._audit = audit

    async def record(
        self,
        run: RunAuditContext,
        *,
        evidence_refs: tuple[str, ...],
        status: str,
        response_status: str | None,
        error_code: str | None,
    ) -> None:
        await self._audit.append(
            RunAuditRecord(
                occurred_at=datetime.now(timezone.utc),
                run_id=run.run_id,
                session_id=run.session_id,
                session_revision=run.session_revision,
                project_id=run.project_id,
                actor_id=run.actor_id,
                environment_id=run.environment_id,
                model_id=run.model_id,
                agent_version=run.agent_version,
                workflow_id=run.workflow_id,
                workflow_version=run.workflow_version,
                prompt_version=run.prompt_version,
                policy_version=run.policy_version,
                evidence_refs=evidence_refs,
                status=status,
                response_status=response_status,
                error_code=error_code,
            )
        )
