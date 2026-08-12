"""Deterministic startup recovery without external-effect replay."""

from dataclasses import dataclass

from fleetops.agents.fleetops.session_store import SessionStore
from fleetops.agents.fleetops.tool_calls import ToolCallRecord


@dataclass(frozen=True, slots=True)
class RecoveryRule:
    terminal: str
    automatically_replayable: bool


RECOVERY_MATRIX = {
    "proposed_before_prepare": RecoveryRule("interrupted", True),
    "prepare_before_action_commit": RecoveryRule("interrupted", True),
    "action_committed_before_approval": RecoveryRule("awaiting_interaction", False),
    "approved_before_authorization_consume": RecoveryRule("awaiting_interaction", False),
    "authorization_consumed_claimed": RecoveryRule("running", False),
    "adapter_started_without_receipt": RecoveryRule("unknown", False),
    "effect_confirmed_before_receipt_commit": RecoveryRule("unknown", False),
    "receipt_committed_before_projection": RecoveryRule("existing_terminal", False),
}


class SessionRecoveryService:
    def __init__(self, store: SessionStore) -> None:
        self._store = store

    async def recover(self) -> tuple[ToolCallRecord, ...]:
        await self._store.initialize()
        recover = getattr(self._store, "recover_incomplete_tool_calls")
        return await recover()
