"""The single production projection path for model history."""

from __future__ import annotations

from fleetops.context.token_counter import TokenEstimator
from fleetops.llm.types import LLMMessage, LLMRole


class ContextProjector:
    def __init__(self, estimator: TokenEstimator) -> None:
        self._estimator = estimator

    def project_messages(
        self,
        messages: tuple[LLMMessage, ...],
        *,
        max_tokens: int,
        summary: str,
        recent_plain_messages: int = 6,
        recent_tool_exchanges: int = 4,
        preserve_recent_tokens: int | None = None,
        protected_call_ids: tuple[str, ...] = (),
        tail_turns: int = 2,
    ) -> tuple[tuple[LLMMessage, ...], bool]:
        if self._tokens(messages) <= max_tokens:
            return messages, False
        blocks = self._blocks(messages)
        protected = {
            block
            for block in blocks
            if any(
                call.id in protected_call_ids
                for call in messages[block[0]].tool_calls
            )
        }
        if preserve_recent_tokens is None:
            tool_blocks = tuple(
                block for block in blocks if messages[block[0]].tool_calls
            )
            selected = set(tool_blocks[-recent_tool_exchanges:])
            plain = tuple(
                block
                for block in blocks
                if len(block) == 1 and not messages[block[0]].tool_calls
            )
            selected.update(plain[-recent_plain_messages:])
            if tool_blocks:
                selected.add(tool_blocks[-1])
        else:
            selected = set(protected)
            total = sum(self._block_tokens(messages, block) for block in protected)
            turns = self._turns(messages, blocks)[-tail_turns:]
            for turn in reversed(turns):
                pending = tuple(block for block in turn if block not in selected)
                tokens = sum(self._block_tokens(messages, block) for block in pending)
                if total + tokens <= preserve_recent_tokens:
                    selected.update(pending)
                    total += tokens
                    continue
                for block in reversed(pending):
                    tokens = self._block_tokens(messages, block)
                    if selected and total + tokens > preserve_recent_tokens:
                        break
                    selected.add(block)
                    total += tokens
                break
        projected = self._render(messages, blocks, selected, summary)
        removable = [
            block for block in blocks if block in selected and block not in protected
        ]
        while self._tokens(projected) > max_tokens and len(removable) > 1:
            selected.remove(removable.pop(0))
            projected = self._render(messages, blocks, selected, summary)
        return projected, True

    def _block_tokens(
        self, messages: tuple[LLMMessage, ...], block: tuple[int, ...]
    ) -> int:
        return self._tokens(tuple(messages[index] for index in block))

    @staticmethod
    def _turns(
        messages: tuple[LLMMessage, ...],
        blocks: tuple[tuple[int, ...], ...],
    ) -> tuple[tuple[tuple[int, ...], ...], ...]:
        turns = []
        current = []
        for block in blocks:
            if messages[block[0]].role is LLMRole.USER and current:
                turns.append(tuple(current))
                current = []
            current.append(block)
        if current:
            turns.append(tuple(current))
        return tuple(turns)

    def _tokens(self, messages: tuple[LLMMessage, ...]) -> int:
        return sum(
            self._estimator.count_text(message.content or "")
            + sum(self._estimator.count_text(call.arguments_json) for call in message.tool_calls)
            for message in messages
        )

    @staticmethod
    def _blocks(messages: tuple[LLMMessage, ...]) -> tuple[tuple[int, ...], ...]:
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
            while index < len(messages) and messages[index].role is LLMRole.TOOL and messages[index].tool_call_id in call_ids:
                block.append(index)
                index += 1
            blocks.append(tuple(block))
        return tuple(blocks)

    @staticmethod
    def _render(
        messages: tuple[LLMMessage, ...],
        blocks: tuple[tuple[int, ...], ...],
        selected: set[tuple[int, ...]],
        summary: str,
    ) -> tuple[LLMMessage, ...]:
        tail = tuple(messages[index] for block in blocks if block in selected for index in block)
        return (LLMMessage(role=LLMRole.SYSTEM, content=summary), *tail)
