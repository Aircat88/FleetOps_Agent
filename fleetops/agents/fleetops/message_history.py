"""LLM history projection for ToolCalls suspended by governance."""

from fleetops.llm.types import LLMMessage


def collapse_suspended_call_history(
    messages: tuple[LLMMessage, ...], call_id: str
) -> tuple[LLMMessage, ...]:
    """Keep the original call and discard its superseded planning exchange."""

    for index, message in enumerate(messages):
        if any(call.id == call_id for call in message.tool_calls):
            return messages[: index + 1]
    raise ValueError("frozen ToolCall is missing from Session history")
