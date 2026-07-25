"""Bounded projection of governed capability results into model context."""

from __future__ import annotations

import json

from fleetops.tools.core.types import ToolOutcome
from fleetops.agents.fleetops.schemas import CapabilityResultPayload
from fleetops.config.context import ContextSettings
from fleetops.context.token_counter import HeuristicTokenEstimator


class FleetOpsContextAssembler:
    def __init__(self, settings: ContextSettings) -> None:
        self._settings = settings
        self._estimator = HeuristicTokenEstimator()

    def project_tool_outcome(self, outcome: ToolOutcome) -> tuple[str, bool]:
        result = outcome.result
        payload = CapabilityResultPayload(
            status=result.status,
            directive=outcome.directive,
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
        if self._fits(serialized):
            return serialized, False
        return self._valid_json_preview(payload, serialized), True

    def _valid_json_preview(
        self, payload: dict, serialized: str
    ) -> str:
        original_bytes = len(serialized.encode("utf-8"))

        def render(size: int) -> str:
            if size:
                excerpt = f"{serialized[:size]}\n...\n{serialized[-size:]}"
            else:
                excerpt = ""
            preview = {
                "status": payload["status"],
                "directive": payload["directive"],
                "summary": "Tool result was truncated; use evidence_refs for the canonical result.",
                "data": {
                    "truncated": True,
                    "original_bytes": original_bytes,
                    "preview": excerpt,
                },
                "error_code": payload["error_code"],
                "evidence_refs": payload["evidence_refs"],
            }
            return json.dumps(
                preview,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )

        minimum = render(0)
        if not self._fits(minimum):
            raise ValueError("tool-result context budget is too small for JSON metadata")
        best = minimum
        low, high = 0, len(serialized) // 2
        while low <= high:
            size = (low + high) // 2
            candidate = render(size)
            if self._fits(candidate):
                best = candidate
                low = size + 1
            else:
                high = size - 1
        return best

    def _fits(self, content: str) -> bool:
        return (
            len(content) <= self._settings.max_packet_chars
            and len(content.encode("utf-8")) <= self._settings.max_packet_bytes
            and self._estimator.count_text(content)
            <= self._settings.max_evidence_tokens
        )
