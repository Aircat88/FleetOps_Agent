"""Centralized, sanitized Knowledge audit writes."""

from __future__ import annotations

import logging

from fleetops.application.ports.audit import AuditPort, KnowledgeAuditRecord


_LOGGER = logging.getLogger(__name__)


class KnowledgeAuditWriter:
    """Keeps audit I/O failures visible without corrupting completed imports."""

    def __init__(self, audit: AuditPort) -> None:
        self._audit = audit
        self.error_code: str | None = None

    async def append(self, record: KnowledgeAuditRecord) -> None:
        try:
            await self._audit.append(record)
            self.error_code = None
        except OSError:
            self.error_code = "knowledge_audit_unavailable"
            _LOGGER.warning("knowledge_audit_write_failed code=%s", self.error_code)
