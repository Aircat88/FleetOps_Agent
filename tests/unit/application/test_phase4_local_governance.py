import pytest

from fleetops.application.services.prepared_action_service import (
    ActionPreview,
    EffectDescriptor,
    PolicySnapshot,
    PreparedActionError,
    PreparedActionService,
    ReplaySemantics,
    LocalExecutionSnapshot,
    NoExecutionSnapshot,
)
from fleetops.application.services.verification_service import VerificationContract


def _action():
    return PreparedActionService().create(
        actor_id="operator", session_id="session-1",
        session_scope_revision=2, config_revision=3, environment_id="demo",
        root_user_message_id="root-1", source_run_id="run-1",
        source_call_id="call-1", requested_by="model", tool_name="edit_file",
        tool_version="1", tool_schema_hash="a" * 64,
        parser_id=None, parser_version=None, executor_version="workspace-v1",
        adapter_version=None,
        normalized_arguments={"path": "test.txt", "content": "value"},
        resolved_targets=(), workspace_root="D:/workspace", identity_refs=(),
        inventory_snapshot_id=None, execution_snapshot=NoExecutionSnapshot(),
        effect=EffectDescriptor(effect_class="write", external_side_effect=True, reversible=True),
        preview=ActionPreview(kind="workspace.edit", summary="Edit test.txt", details={"path": "test.txt"}),
        verification_contract=VerificationContract(
            contract_id="workspace:test.txt", required=True, owner="tool",
            method="workspace_content_hash", target_refs=("test.txt",),
            success_criteria={"matches": True}, unavailable_policy="block",
        ),
        replay_semantics=ReplaySemantics.NON_REPLAYABLE, idempotency_key=None,
        policy_snapshot=PolicySnapshot(
            policy_version="policy-v1", config_revision=3,
            session_scope_revision=2, capability_clauses=(), rule_set_refs=(),
        ),
    )


def test_prepared_action_hash_binds_every_nested_execution_fact():
    action = _action()
    PreparedActionService.verify(action)
    with pytest.raises(PreparedActionError, match="hash"):
        PreparedActionService.verify(
            action.model_copy(update={"workspace_root": "D:/other"})
        )


def test_prepared_action_timestamps_and_identity_are_runtime_owned():
    action = _action()
    assert action.action_id.startswith("action-")
    assert action.expires_at > action.created_at
    assert action.action_hash != "0" * 64


def test_legacy_empty_execution_snapshot_upgrades_to_typed_none():
    payload = _action().model_dump(mode="json")
    payload["execution_snapshot"] = {}

    restored = type(_action()).model_validate(payload)

    assert isinstance(restored.execution_snapshot, NoExecutionSnapshot)


def test_local_execution_snapshot_requires_typed_frozen_execution():
    with pytest.raises(Exception):
        LocalExecutionSnapshot.model_validate({
            "kind": "local_execution",
            "schema_version": "v1",
            "execution": {"schema_version": "unsupported"},
        })
