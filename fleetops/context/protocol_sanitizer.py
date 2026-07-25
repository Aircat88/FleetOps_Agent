"""Repair only the model-facing copy of LLM tool-message history."""

from __future__ import annotations

from dataclasses import dataclass

from fleetops.llm.types import LLMMessage, LLMRole, LLMToolCall

MISSING_TOOL_RESULT_CONTENT = (
    "Tool result unavailable in model context; do not treat this as tool evidence."
)
EMPTY_TOOL_RESULT_CONTENT = (
    "Tool returned no model-visible content; consult governed evidence if available."
)


@dataclass(frozen=True, slots=True)
class ProtocolSanitizationResult:
    messages: tuple[LLMMessage, ...]
    repairs: tuple[str, ...]


def sanitize_tool_protocol(
    messages: tuple[LLMMessage, ...],
) -> ProtocolSanitizationResult:
    """Return a Provider-valid copy without mutating persisted Agent state."""

    repaired: list[LLMMessage] = []
    repairs: list[str] = []
    pending: list[LLMToolCall] = []
    seen_call_ids: set[str] = set()

    def backfill_pending() -> None:
        for call in pending:
            repaired.append(
                LLMMessage(
                    role=LLMRole.TOOL,
                    tool_call_id=call.id,
                    content=MISSING_TOOL_RESULT_CONTENT,
                )
            )
            repairs.append("missing_tool_result_backfilled")
        pending.clear()

    for message in messages:
        if message.role is LLMRole.TOOL:
            matching_index = next(
                (
                    index
                    for index, call in enumerate(pending)
                    if call.id == message.tool_call_id
                ),
                None,
            )
            if matching_index is None:
                repairs.append("orphan_tool_result_dropped")
                continue
            pending.pop(matching_index)
            if message.content and message.content.strip():
                repaired.append(message)
            else:
                repaired.append(
                    LLMMessage(
                        role=LLMRole.TOOL,
                        tool_call_id=message.tool_call_id,
                        content=EMPTY_TOOL_RESULT_CONTENT,
                    )
                )
                repairs.append("empty_tool_result_replaced")
            continue

        backfill_pending()
        if message.role is not LLMRole.ASSISTANT or not message.tool_calls:
            repaired.append(message)
            continue

        valid_calls_list: list[LLMToolCall] = []
        for call in message.tool_calls:
            if (
                not call.id
                or not call.id.strip()
                or not call.name
                or not call.name.strip()
                or call.id in seen_call_ids
            ):
                continue
            valid_calls_list.append(call)
            seen_call_ids.add(call.id)
        valid_calls = tuple(valid_calls_list)
        if len(valid_calls) != len(message.tool_calls):
            repairs.append("malformed_tool_call_dropped")
        if not valid_calls:
            if message.content is not None and message.content.strip():
                repaired.append(
                    LLMMessage(role=LLMRole.ASSISTANT, content=message.content)
                )
            else:
                repairs.append("empty_assistant_message_dropped")
            continue
        assistant = (
            message
            if valid_calls == message.tool_calls
            else LLMMessage(
                role=LLMRole.ASSISTANT,
                content=message.content,
                tool_calls=valid_calls,
            )
        )
        repaired.append(assistant)
        pending.extend(valid_calls)

    backfill_pending()
    return ProtocolSanitizationResult(tuple(repaired), tuple(repairs))
