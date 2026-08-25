"""Bounded projection of governed capability results into model context."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable

from fleetops.tools.core.types import ToolErrorInfo, ToolOutcome
from fleetops.agents.fleetops.schemas import (
    CapabilityResultPayload,
    ToolErrorPayload,
    ToolValidationIssuePayload,
)
from fleetops.config.context import ContextSettings
from fleetops.context.token_counter import HeuristicTokenEstimator
from fleetops.context.projector import ContextProjector
from fleetops.context.compaction import (
    CompactionResult,
    ContextBudget,
    ContextCompactor,
    calculate_context_budget,
)
from fleetops.context.working_summary import WorkingSummarySettings
from fleetops.context.instructions import ProjectInstructionResolver
from fleetops.llm.types import LLMMessage, LLMToolSpec

class FleetOpsContextAssembler:
    def __init__(self, settings: ContextSettings) -> None:
        self._settings = settings
        self._estimator = HeuristicTokenEstimator()
        self._projector = ContextProjector(self._estimator)
        self._instructions = ProjectInstructionResolver()
        self._compactor = ContextCompactor(
            self._estimator,
            max_input_tokens=settings.max_tokens,
            trigger_percent=settings.compaction_trigger_percent,
            buffer_tokens=settings.compaction_buffer_tokens,
            summary_output_tokens=settings.compaction_output_tokens,
            preserve_recent_min_tokens=settings.preserve_recent_min_tokens,
            preserve_recent_max_tokens=settings.preserve_recent_max_tokens,
            tool_output_max_chars=settings.compaction_tool_output_chars,
            tail_turns=settings.compaction_tail_turns,
        )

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
            return serialized, result.truncated
        return self._valid_json_preview(payload, serialized), True

    def needs_compaction(
        self,
        messages: tuple[LLMMessage, ...],
        *,
        context_window_tokens: int | None,
        max_output_tokens: int | None,
        fixed_messages: tuple[LLMMessage, ...] = (),
        tools: tuple[LLMToolSpec, ...] = (),
    ) -> bool:
        token_count = self._message_tokens(messages)
        if context_window_tokens is not None:
            token_count += self._message_tokens(fixed_messages)
            token_count += self._tool_tokens(tools)
        if not self._settings.compaction_auto:
            return False
        if context_window_tokens is None:
            return self._compactor.should_compact(
                token_count,
                context_window_tokens=None,
                max_output_tokens=max_output_tokens,
            )
        return token_count >= self.context_budget(
            context_window_tokens=context_window_tokens,
            model_max_output_tokens=max_output_tokens,
        ).auto_compact_threshold

    def context_budget(
        self,
        *,
        context_window_tokens: int,
        model_max_output_tokens: int | None,
    ) -> ContextBudget:
        """Return the frozen per-model budget used by admission and every request."""

        return calculate_context_budget(
            provider_context_window=context_window_tokens,
            model_max_output_tokens=model_max_output_tokens,
            auto_compact_buffer_tokens=self._settings.auto_compact_buffer_tokens,
            manual_blocking_buffer_tokens=self._settings.manual_blocking_buffer_tokens,
            summary_reserve_tokens=self._settings.compaction_summary_reserve_tokens,
        )

    def validate_admission_floor(
        self, *, fixed_messages: tuple[LLMMessage, ...], tools: tuple[LLMToolSpec, ...],
        context_window_tokens: int, model_max_output_tokens: int | None,
    ) -> None:
        """Ensure a claimed Run can retain fixed context and a minimum tail."""

        budget = self.context_budget(
            context_window_tokens=context_window_tokens,
            model_max_output_tokens=model_max_output_tokens,
        )
        floor = (
            self._message_tokens(fixed_messages) + self._tool_tokens(tools)
            + self._settings.preserve_recent_min_tokens
        )
        if floor >= budget.effective_context_window:
            raise ValueError("context_budget_invalid")

    async def compact(
        self,
        records: tuple[object, ...],
        *,
        context_window_tokens: int | None,
        max_output_tokens: int | None,
        protected_facts: tuple[str, ...],
        protected_call_ids: tuple[str, ...] = (),
        summarize: Callable[[str, int], Awaitable[str]],
    ) -> CompactionResult | None:
        return await self._compactor.compact(
            records,
            context_window_tokens=context_window_tokens,
            max_output_tokens=max_output_tokens,
            protected_facts=protected_facts,
            protected_call_ids=protected_call_ids,
            summarize=summarize,
        )

    def compact_with_working_summary(
        self,
        records: tuple[object, ...], *, summary: str,
        last_summarized_message_id: str | None,
        context_window_tokens: int | None, max_output_tokens: int | None,
    ) -> CompactionResult | None:
        return self._compactor.compact_with_working_summary(
            records, summary=summary,
            last_summarized_message_id=last_summarized_message_id,
            context_window_tokens=context_window_tokens,
            max_output_tokens=max_output_tokens,
        )

    def project_compacted_history(
        self,
        messages: tuple[LLMMessage, ...],
        *,
        summary: str,
        context_window_tokens: int | None,
        max_output_tokens: int | None,
        fixed_messages: tuple[LLMMessage, ...] = (),
        tools: tuple[LLMToolSpec, ...] = (),
        protected_call_ids: tuple[str, ...] = (),
    ) -> tuple[LLMMessage, ...]:
        budget = self._compactor.budget(
            context_window_tokens=context_window_tokens,
            max_output_tokens=max_output_tokens,
        )
        available = budget.usable_input_tokens
        if context_window_tokens is not None:
            available = self.context_budget(
                context_window_tokens=context_window_tokens,
                model_max_output_tokens=max_output_tokens,
            ).effective_context_window
            available -= self._message_tokens(fixed_messages) + self._tool_tokens(tools)
        projected, _ = self._projector.project_messages(
            messages,
            max_tokens=max(1, available),
            summary=summary,
            preserve_recent_tokens=min(
                budget.preserve_recent_tokens, max(1, available // 2)
            ),
            protected_call_ids=protected_call_ids,
            tail_turns=self._settings.compaction_tail_turns,
        )
        return projected

    @staticmethod
    def project_working_summary_history(
        messages: tuple[LLMMessage, ...], *, summary: str, tail_message_count: int,
    ) -> tuple[LLMMessage, ...]:
        if tail_message_count < 1:
            raise ValueError("working summary history requires a non-empty tail")
        return (LLMMessage(role=LLMRole.SYSTEM, content=summary),) + messages[-tail_message_count:]

    def fits_request(
        self,
        messages: tuple[LLMMessage, ...],
        tools: tuple[LLMToolSpec, ...],
        *,
        context_window_tokens: int | None,
        max_output_tokens: int | None,
    ) -> bool:
        if context_window_tokens is None:
            return True
        budget = self._compactor.budget(
            context_window_tokens=context_window_tokens,
            max_output_tokens=max_output_tokens,
        )
        available = (
            self.context_budget(
                context_window_tokens=context_window_tokens,
                model_max_output_tokens=max_output_tokens,
            ).effective_context_window
            if context_window_tokens is not None
            else budget.usable_input_tokens
        )
        return (
            self._message_tokens(messages) + self._tool_tokens(tools)
            < available
        )

    def request_telemetry(
        self,
        *,
        fixed_messages: tuple[LLMMessage, ...],
        history: tuple[LLMMessage, ...],
        tools: tuple[LLMToolSpec, ...],
        context_window_tokens: int | None,
        max_output_tokens: int | None,
    ) -> tuple[int, int, int, int | None]:
        fixed = self._message_tokens(fixed_messages)
        history_tokens = self._message_tokens(history)
        tool_tokens = self._tool_tokens(tools)
        usable = (
            self.context_budget(
                context_window_tokens=context_window_tokens,
                model_max_output_tokens=max_output_tokens,
            ).effective_context_window
            if context_window_tokens is not None else None
        )
        return fixed, history_tokens, tool_tokens, usable

    def fixed_input_tokens(
        self,
        messages: tuple[LLMMessage, ...],
        tools: tuple[LLMToolSpec, ...],
    ) -> int:
        """Estimate a startup-fixed request prefix with the runtime estimator."""

        return self._message_tokens(messages) + self._tool_tokens(tools)

    @property
    def working_summary_settings(self) -> WorkingSummarySettings:
        return WorkingSummarySettings(
            start_tokens=self._settings.working_summary_start_tokens,
            update_delta_tokens=self._settings.working_summary_update_delta_tokens,
            minimum_tool_calls=self._settings.working_summary_minimum_tool_calls,
            output_tokens=self._settings.working_summary_output_tokens,
            input_tokens=self._settings.working_summary_input_tokens,
        )

    @property
    def token_estimator(self) -> HeuristicTokenEstimator:
        return self._estimator

    @property
    def working_summary_enabled(self) -> bool:
        return self._settings.working_summary_enabled

    def usable_input_tokens(
        self,
        *,
        context_window_tokens: int,
        max_output_tokens: int | None = None,
    ) -> int:
        return self.context_budget(
            context_window_tokens=context_window_tokens,
            model_max_output_tokens=max_output_tokens,
        ).effective_context_window

    def _message_tokens(self, messages: tuple[LLMMessage, ...]) -> int:
        return sum(
            self._estimator.count_text(message.content or "")
            + sum(
                self._estimator.count_text(call.arguments_json)
                for call in message.tool_calls
            )
            for message in messages
        )

    def _tool_tokens(self, tools: tuple[LLMToolSpec, ...]) -> int:
        return sum(self._estimator.count_text(item.model_dump_json()) for item in tools)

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
            failed_precondition=error.failed_precondition,
            repair_owner=error.repair_owner,
            retry_policy=error.retry_policy,
            required_change=error.required_change,
            fact_ref=error.fact_ref,
            observed_version=error.observed_version,
            correlation_id=error.correlation_id,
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
