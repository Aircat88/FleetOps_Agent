"""Composition adapter for lifecycle audit without coupling the Registry to storage."""

from __future__ import annotations

from fleetops.application.ports.audit import AuditPort, PluginLifecycleAuditRecord
from fleetops.application.ports.plugin import PluginLifecycleEvent, PluginLifecycleObserver


class AuditPluginLifecycleObserver(PluginLifecycleObserver):
    def __init__(self, audit: AuditPort) -> None:
        self._audit = audit

    async def record(self, event: PluginLifecycleEvent) -> None:
        await self._audit.append(
            PluginLifecycleAuditRecord(
                occurred_at=event.occurred_at,
                plugin_id=event.plugin_id,
                implementation_id=event.implementation_id,
                implementation_version=event.implementation_version,
                phase=event.phase,
                previous_status=event.previous_status,
                status=event.status,
                code=event.code,
                safe_summary=event.safe_summary,
                correlation_id=event.correlation_id,
            )
        )
