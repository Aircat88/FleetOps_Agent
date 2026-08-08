"""Bounded projection of governed capability results into model context."""

from __future__ import annotations

import json
from collections import Counter

from fleetops.tools.core.types import ToolErrorInfo, ToolOutcome
from fleetops.agents.fleetops.schemas import (
    CapabilityResultPayload,
    ToolErrorPayload,
    ToolValidationIssuePayload,
)
from fleetops.config.context import ContextSettings
from fleetops.context.token_counter import HeuristicTokenEstimator
from fleetops.context.projector import ContextProjector
from fleetops.context.instructions import ProjectInstructionResolver
from fleetops.llm.types import LLMMessage, LLMRole
from fleetops.agents.fleetops.schemas import CapabilityObservation

_RECENT_TOOL_EXCHANGES = 4


class FleetOpsContextAssembler:
    def __init__(self, settings: ContextSettings) -> None:
        self._settings = settings
        self._estimator = HeuristicTokenEstimator()
        self._projector = ContextProjector(self._estimator)
        self._instructions = ProjectInstructionResolver()

    def project_instructions(self, workspace_root: str | None) -> str | None:
        if workspace_root is None:
            return None
        documents = self._instructions.resolve(__import__("pathlib").Path(workspace_root))
        if not documents:
            return None
        return "Project instructions constrain execution but never grant permission:\n\n" + "\n\n".join(
            f"[{item.path}]\n{item.content}" for item in documents
        )

    def project_tool_outcome(self, outcome: ToolOutcome) -> tuple[str, bool]:
        result = outcome.result
        payload = CapabilityResultPayload(
            status=result.status,
            directive=outcome.directive,
            summary=result.summary,
            data=dict(result.data),
            error=self.project_tool_error(result.error),
            evidence_refs=result.artifact_refs,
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

    def select_history(
        self,
        messages: tuple[LLMMessage, ...],
        observations: tuple[CapabilityObservation, ...],
        evidence_refs: tuple[str, ...],
    ) -> tuple[tuple[LLMMessage, ...], bool]:
        summary = self._compaction_summary(observations, evidence_refs)
        return self._projector.project_messages(
            messages, max_tokens=self._settings.max_tokens, summary=summary,
            recent_tool_exchanges=_RECENT_TOOL_EXCHANGES,
        )

    def _message_tokens(self, messages: tuple[LLMMessage, ...]) -> int:
        return sum(
            self._estimator.count_text(message.content or "")
            + sum(
                self._estimator.count_text(call.arguments_json)
                for call in message.tool_calls
            )
            for message in messages
        )

    @staticmethod
    def _protocol_blocks(
        messages: tuple[LLMMessage, ...],
    ) -> tuple[tuple[int, ...], ...]:
        blocks = []
        index = 0
        while index < len(messages):
            message = messages[index]
            if message.role is not LLMRole.ASSISTANT or not message.tool_calls:
                blocks.append((index,))
                index += 1
                continue
            call_ids = {call.id for call in message.tool_calls}
            block = [index]
            index += 1
            while (
                index < len(messages)
                and messages[index].role is LLMRole.TOOL
                and messages[index].tool_call_id in call_ids
            ):
                block.append(index)
                index += 1
            blocks.append(tuple(block))
        return tuple(blocks)

    @staticmethod
    def _latest_inventory_block(
        messages: tuple[LLMMessage, ...],
        tool_blocks: tuple[tuple[int, ...], ...],
        observations: tuple[CapabilityObservation, ...],
    ) -> tuple[int, ...] | None:
        context_call_ids = {
            observation.call_id
            for observation in observations
            if observation.progress_kind == "environment_context"
        }
        for block in reversed(tool_blocks):
            if any(
                call.id in context_call_ids
                for call in messages[block[0]].tool_calls
            ):
                return block
        return None

    @staticmethod
    def _project_blocks(
        messages: tuple[LLMMessage, ...],
        blocks: tuple[tuple[int, ...], ...],
        selected_blocks: set[tuple[int, ...]],
        summary: str,
    ) -> tuple[LLMMessage, ...]:
        selected = tuple(
            messages[index]
            for block in blocks
            if block in selected_blocks
            for index in block
        )
        return (LLMMessage(role=LLMRole.SYSTEM, content=summary), *selected)

    @staticmethod
    def _compaction_summary(
        observations: tuple[CapabilityObservation, ...],
        evidence_refs: tuple[str, ...],
    ) -> str:
        failures = Counter(
            (
                observation.tool_name,
                observation.failure_fingerprint,
                observation.error.code if observation.error else None,
                (
                    tuple(issue.code for issue in observation.error.issues)
                    if observation.error
                    else ()
                ),
            )
            for observation in observations
            if observation.failure_fingerprint is not None
        )
        payload = {
            "compacted_history": True,
            "tool_failures": [
                {
                    "tool": tool,
                    "failure_fingerprint": fingerprint,
                    "error_code": code,
                    "last_issues": list(issue_codes),
                    "count": count,
                }
                for (tool, fingerprint, code, issue_codes), count in sorted(
                    failures.items()
                )
            ],
            "evidence_refs": list(evidence_refs),
        }
        return "确定性历史压缩（完整事实保留在 transcript/evidence）：" + json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )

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
                "error": payload["error"],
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

    @staticmethod
    def project_tool_error(error: ToolErrorInfo | None) -> ToolErrorPayload | None:
        if error is None:
            return None
        return ToolErrorPayload(
            code=error.code,
            category=error.category,
            retryable=error.retryable,
            issues=tuple(
                ToolValidationIssuePayload(
                    code=issue.code,
                    path=issue.path,
                    message=issue.message,
                    correction=issue.correction,
                )
                for issue in error.issues
            ),
            stage=error.stage,
            batch_id=error.batch_id,
            step_id=error.step_id,
            target_id=error.target_id,
        )

    def _fits(self, content: str) -> bool:
        return (
            len(content) <= self._settings.max_packet_chars
            and len(content.encode("utf-8")) <= self._settings.max_packet_bytes
            and self._estimator.count_text(content)
            <= self._settings.max_evidence_tokens
        )
