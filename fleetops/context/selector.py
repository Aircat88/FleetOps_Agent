"""Deterministic context selection and trust-aware structuring."""

from __future__ import annotations

from dataclasses import replace

from fleetops.context.token_counter import TokenEstimator
from fleetops.context.truncator import ContextTruncator, TruncationDirection
from fleetops.context.types import (
    ContextAccessError,
    ContextBudgetError,
    ContextKind,
    ContextPacket,
    ContextSelectionResult,
    DroppedContextPacket,
    Sensitivity,
    TrustLevel,
)


_SECTIONS = (
    ("Instructions", (ContextKind.INSTRUCTION,)),
    ("Task", (ContextKind.TASK,)),
    ("Inventory", (ContextKind.INVENTORY,)),
    ("Evidence", (ContextKind.EVIDENCE,)),
    ("Other Context", (ContextKind.HISTORY, ContextKind.KNOWLEDGE)),
)


class ContextSelector:
    def __init__(
        self,
        estimator: TokenEstimator,
        *,
        max_packet_bytes: int = 64 * 1024,
        max_packet_chars: int = 64 * 1024,
    ) -> None:
        if min(max_packet_bytes, max_packet_chars) <= 0:
            raise ValueError("packet limits must be positive")
        self._estimator = estimator
        self._truncator = ContextTruncator(estimator)
        self._max_packet_bytes = max_packet_bytes
        self._max_packet_chars = max_packet_chars

    def select(
        self,
        packets: tuple[ContextPacket, ...],
        *,
        max_tokens: int,
        allow_restricted: bool,
    ) -> ContextSelectionResult:
        if max_tokens <= 0:
            raise ValueError("max_tokens must be positive")
        packet_ids = tuple(packet.packet_id for packet in packets)
        if len(packet_ids) != len(set(packet_ids)):
            raise ValueError("context packet IDs must be unique")

        ordered = sorted(packets, key=lambda item: (item.priority, item.packet_id))
        selected: list[ContextPacket] = []
        dropped: list[DroppedContextPacket] = []
        used = 0

        for packet in (item for item in ordered if item.required):
            if packet.sensitivity is Sensitivity.RESTRICTED and not allow_restricted:
                raise ContextAccessError(
                    f"required restricted packet is not allowed: {packet.packet_id}"
                )
            if used + packet.estimated_tokens > max_tokens:
                raise ContextBudgetError("required context exceeds the token budget")
            selected.append(packet)
            used += packet.estimated_tokens

        for packet in (item for item in ordered if not item.required):
            if packet.sensitivity is Sensitivity.RESTRICTED and not allow_restricted:
                dropped.append(DroppedContextPacket(packet.packet_id, "restricted"))
                continue
            within_bytes = len(packet.content.encode("utf-8")) <= self._max_packet_bytes
            within_chars = len(packet.content) <= self._max_packet_chars
            if used + packet.estimated_tokens <= max_tokens and within_bytes and within_chars:
                selected.append(packet)
                used += packet.estimated_tokens
                continue
            remaining = max_tokens - used
            if packet.truncatable and remaining > 0:
                direction = (
                    TruncationDirection.TAIL
                    if packet.kind is ContextKind.EVIDENCE
                    else TruncationDirection.HEAD_TAIL
                    if packet.kind is ContextKind.INVENTORY
                    else TruncationDirection.HEAD
                )
                try:
                    preview = self._truncator.truncate(
                        packet.content,
                        evidence_ref=packet.evidence_ref,
                        max_tokens=remaining,
                        max_bytes=self._max_packet_bytes,
                        max_chars=self._max_packet_chars,
                        direction=direction,
                    )
                except ValueError:
                    dropped.append(
                        DroppedContextPacket(packet.packet_id, "insufficient_budget")
                    )
                    continue
                selected.append(
                    replace(
                        packet,
                        content=preview.content,
                        estimated_tokens=preview.estimated_tokens,
                        truncatable=False,
                    )
                )
                used += preview.estimated_tokens
                continue
            dropped.append(DroppedContextPacket(packet.packet_id, "insufficient_budget"))

        frozen = tuple(selected)
        return ContextSelectionResult(
            selected=frozen,
            dropped=tuple(dropped),
            structured_text=structure_packets(frozen),
            estimated_tokens=used,
        )


def structure_packets(packets: tuple[ContextPacket, ...]) -> str:
    parts: list[str] = []
    for title, kinds in _SECTIONS:
        members = [packet for packet in packets if packet.kind in kinds]
        if not members:
            continue
        rendered = []
        for packet in members:
            content = packet.content
            if packet.trust is TrustLevel.UNTRUSTED:
                content = f"[UNTRUSTED DATA source={packet.source_id}]\n{content}"
            rendered.append(f"[{packet.packet_id}]\n{content}")
        parts.append(f"## {title}\n" + "\n\n".join(rendered))
    return "\n\n".join(parts)
