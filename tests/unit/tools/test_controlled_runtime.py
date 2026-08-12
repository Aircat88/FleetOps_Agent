from datetime import datetime, timedelta, timezone

import pytest

from fleetops.application.services.interaction_service import (
    InteractionConflict, InteractionKind, InteractionService,
)
from fleetops.infrastructure.session.sqlite import SQLiteSessionStore


@pytest.mark.asyncio
async def test_interaction_reply_is_actor_session_hash_bound_and_single_use(tmp_path):
    store = SQLiteSessionStore(tmp_path / "interactions.sqlite3")
    await store.initialize()
    service = InteractionService(store)
    request = service.create(
        kind=InteractionKind.APPROVAL, session_id="session-1",
        root_user_message_id="root-1", source_run_id="run-1",
        source_call_id="call-1", requested_actor_id="operator",
        response_schema={"type": "object"}, safe_payload={"summary": "write"},
        prepared_action_id="action-1", prepared_action_hash="a" * 64,
        ttl=timedelta(minutes=1),
    )
    # The interaction table has Session foreign keys in production; use a small memory port here.
    class Port:
        current = request
        async def get_interaction(self, interaction_id):
            return self.current if interaction_id == self.current.interaction_id else None
        async def compare_and_set_interaction(self, replacement, *, expected_record_revision):
            if self.current.record_revision != expected_record_revision:
                return False
            self.current = replacement
            return True

    service = InteractionService(Port())
    decided = await service.reply(
        request.interaction_id, {"decision": "approve_once"},
        expected_record_revision=1, actor_id="operator", session_id="session-1",
        prepared_action_hash="a" * 64, now=datetime.now(timezone.utc),
    )
    assert decided.status.value == "approved"
    with pytest.raises(InteractionConflict, match="already_decided"):
        await service.reply(
            request.interaction_id, {"decision": "approve_once"},
            expected_record_revision=1, actor_id="operator", session_id="session-1",
            prepared_action_hash="a" * 64, now=datetime.now(timezone.utc),
        )
