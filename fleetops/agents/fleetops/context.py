"""Bounded projection of governed capability results into model context."""

from __future__ import annotations

import json

from fleetops.agent_runtime.tools.types import ToolResult
from fleetops.agents.fleetops.schemas import CapabilityResultPayload
from fleetops.config.context import ContextSettings
from fleetops.context.token_counter import HeuristicTokenEstimator
from fleetops.context.truncator import ContextTruncator, TruncationDirection


class FleetOpsContextAssembler:
    def __init__(self, settings: ContextSettings) -> None:
        self._settings = settings
        self._truncator = ContextTruncator(HeuristicTokenEstimator())

    def project_tool_result(self, result: ToolResult) -> tuple[str, bool]:
        payload = CapabilityResultPayload(
            status=result.status,
            summary=result.summary,
            data=dict(result.data),
            error_code=result.error.code if result.error else None,
            evidence_refs=result.evidence_refs,
        ).model_dump(mode="json")
        serialized = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        preview = self._truncator.truncate(
            serialized,
            evidence_ref=result.evidence_refs[0] if result.evidence_refs else None,
            max_tokens=self._settings.max_evidence_tokens,
            max_bytes=self._settings.max_packet_bytes,
            max_chars=self._settings.max_packet_chars,
            direction=TruncationDirection.HEAD_TAIL,
        )
        return preview.content, preview.truncated

