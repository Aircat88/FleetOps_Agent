"""Deterministic request-only micro-compaction of old Tool results."""

from __future__ import annotations

from dataclasses import dataclass

from fleetops.llm.types import LLMMessage, LLMRole


OLD_TOOL_RESULT_CONTENT = "[Old tool result content cleared]"


@dataclass(frozen=True, slots=True)
class ToolResultPruneResult:
    messages: tuple[LLMMessage, ...]
    pruned_tool_call_ids: tuple[str, ...]


class ToolResultPruner:
    def __init__(self, *, keep_recent_results: int = 5, max_result_chars: int = 16_000) -> None:
        if keep_recent_results < 0 or max_result_chars < 128:
            raise ValueError("invalid Tool result pruning limits")
        self.keep_recent_results = keep_recent_results
        self.max_result_chars = max_result_chars

    def project(self, messages: tuple[LLMMessage, ...]) -> ToolResultPruneResult:
        tool_indexes = [index for index, item in enumerate(messages) if item.role is LLMRole.TOOL]
        protected = set(tool_indexes[-self.keep_recent_results:])
        # A provider response is atomic: protect every ToolResult paired with
        # the latest assistant ToolCall response, even when it contains more
        # than the ordinary recent-result window.
        latest_call_index = next(
            (index for index in range(len(messages) - 1, -1, -1)
             if messages[index].role is LLMRole.ASSISTANT and messages[index].tool_calls),
            None,
        )
        if latest_call_index is not None:
            call_ids = {call.id for call in messages[latest_call_index].tool_calls}
            protected.update(
                index for index in range(latest_call_index + 1, len(messages))
                if messages[index].role is LLMRole.TOOL and messages[index].tool_call_id in call_ids
            )
        output: list[LLMMessage] = []
        pruned: list[str] = []
        for index, item in enumerate(messages):
            if item.role is not LLMRole.TOOL:
                output.append(item)
                continue
            content = item.content or ""
            if index not in protected and len(content) > self.max_result_chars:
                output.append(LLMMessage(role=LLMRole.TOOL, tool_call_id=item.tool_call_id, content=OLD_TOOL_RESULT_CONTENT))
                if item.tool_call_id:
                    pruned.append(item.tool_call_id)
            elif index not in protected and content:
                output.append(LLMMessage(role=LLMRole.TOOL, tool_call_id=item.tool_call_id, content=OLD_TOOL_RESULT_CONTENT))
                if item.tool_call_id:
                    pruned.append(item.tool_call_id)
            else:
                output.append(item)
        return ToolResultPruneResult(tuple(output), tuple(pruned))
