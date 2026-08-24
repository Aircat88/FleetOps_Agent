"""Audit projection for governed Tool calls."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import json

from pydantic import BaseModel

from fleetops.agent_runtime.run_context import RunContext
from fleetops.application.ports.audit import AuditEvent, AuditPort, AuditRecord
from fleetops.tools.core.types import ToolCallIntent


class ToolAudit:
    def __init__(self, port: AuditPort) -> None:
        self._port = port

    async def append(
        self,
        event: AuditEvent,
        intent: ToolCallIntent,
        run: RunContext,
        target_ids: tuple[str, ...],
        digest: str,
        *,
        status: str | None = None,
        error_code: str | None = None,
        prepared_action_id: str | None = None,
        prepared_action_hash: str | None = None,
        approval_id: str | None = None,
        authorization_id: str | None = None,
    ) -> bool:
        record = AuditRecord(
            event=event,
            occurred_at=datetime.now(timezone.utc),
            run_id=run.run_id,
            call_id=intent.call_id,
            actor_id=run.actor_id,
            environment_id=run.spec.environment_id,
            tool_name=intent.tool_name,
            target_ids=target_ids,
            arguments_digest=digest,
            status=status,
            error_code=error_code,
            prepared_action_id=prepared_action_id,
            prepared_action_hash=prepared_action_hash,
            approval_id=approval_id,
            authorization_id=authorization_id,
            session_id=run.session_id,
            session_revision=run.session_revision,
            project_id=(run.project_access.project_id if run.project_access else None),
            workspace_root=(run.project_access.workspace_root if run.project_access else None),
        )
        try:
            await self._port.append(record)
            return True
        except asyncio.CancelledError:
            raise
        except Exception:
            return False

    @staticmethod
    def input_digest(value: BaseModel) -> str:
        payload = json.dumps(
            value.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()
