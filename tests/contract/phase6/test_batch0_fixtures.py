from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import sqlite3

from pydantic import BaseModel, ConfigDict, ValidationError
import pytest

from tests.contract.phase6 import draft_contracts as contracts


ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "tests" / "fixtures" / "phase6"


def _load_json(name: str) -> dict[str, object]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _create_v5_database(path: Path) -> None:
    sql = (FIXTURES / "v5_lifecycle_fixture.sql").read_text(encoding="utf-8")
    with sqlite3.connect(path) as connection:
        connection.executescript(sql)


def test_revision_conflict_fixture_is_anchored_to_the_recorded_transcript() -> None:
    fixture = _load_json("revision_conflict_failure.json")
    source = ROOT / fixture["source"]["path"]  # type: ignore[index]
    raw = source.read_bytes()
    text = raw.decode("utf-8")

    assert hashlib.sha256(raw).hexdigest() == fixture["source"]["sha256"]  # type: ignore[index]
    assert fixture["session_id"] in text
    assert fixture["run_id"] in text
    submitted_revision_count = text.count('"revision": 1') + text.count(
        '\\"revision\\": 1'
    )
    assert submitted_revision_count >= 3
    assert "task_plan_revision_required" in text
    assert text.count("handler_internal_error") >= 3
    assert '"tools": [{"name": "fleetops_present_plan"' in text
    assert fixture["terminal_error_code"] in text

    observations = fixture["observations"]
    assert [item["tool_name"] for item in observations] == [  # type: ignore[index]
        "read_file",
        "edit_file",
        "fleetops_present_plan",
        "fleetops_present_plan",
        "fleetops_present_plan",
    ]


def test_contract_owner_map_covers_every_frozen_phase6_contract() -> None:
    ownership = _load_json("contract_ownership.json")
    expected = {
        "PreparedAction",
        "GovernanceDecision",
        "InteractionRequest",
        "ToolFailure",
        "RuntimeFailure",
        "VerificationFact",
        "CompletionProposal",
        "TaskRecord",
    }
    assert set(ownership["contracts"]) == expected  # type: ignore[arg-type]
    for item in ownership["contracts"].values():  # type: ignore[union-attr]
        assert item["owner"]
        assert item["store_owner"]
        assert item["state_owner"]
        assert item["open_code_refs"]
        assert item["fleetops_enhancement"]


def test_prepared_action_field_map_matches_the_frozen_guide() -> None:
    assert contracts.model_field_names(contracts.PreparedAction) == frozenset(
        {
            "action_id",
            "action_version",
            "created_at",
            "expires_at",
            "actor_id",
            "session_id",
            "session_scope_revision",
            "config_revision",
            "environment_id",
            "root_user_message_id",
            "source_run_id",
            "source_call_id",
            "requested_by",
            "tool_name",
            "tool_version",
            "tool_schema_hash",
            "parser_id",
            "parser_version",
            "executor_version",
            "adapter_version",
            "normalized_arguments",
            "resolved_targets",
            "workspace_root",
            "identity_refs",
            "inventory_snapshot_id",
            "execution_snapshot",
            "effect",
            "preview",
            "verification_contract",
            "replay_semantics",
            "idempotency_key",
            "policy_snapshot",
            "action_hash",
        }
    )


@pytest.mark.parametrize(
    ("model", "required_fields"),
    [
        (contracts.InteractionRequest, {"interaction_id", "record_revision", "root_user_message_id", "source_call_id", "prepared_action_hash", "requested_actor_id", "expires_at"}),
        (contracts.ToolFailure, {"failed_precondition", "repair_owner", "retry_policy", "required_change", "fact_ref", "observed_version", "correlation_id"}),
        (contracts.RuntimeFailure, {"correlation_id", "stage", "source_call_id", "effect_state"}),
        (contracts.VerificationFact, {"contract_id", "prepared_action_id", "prepared_action_hash", "source_call_id", "disposition", "evidence_refs"}),
        (contracts.CompletionProposal, {"outcome", "answer", "claimed_action_ids", "evidence_refs", "unknown_action_ids", "unavailable_verification_ids"}),
    ],
)
def test_frozen_contracts_include_required_identity_and_safety_fields(
    model: type[BaseModel], required_fields: set[str]
) -> None:
    assert required_fields <= contracts.model_field_names(model)


def test_model_owned_task_record_schema_rejects_runtime_metadata() -> None:
    payload = {
        "goal": "inspect then update",
        "steps": [
            {
                "local_ref": "inspect",
                "title": "Inspect current state",
                "status": "in_progress",
                "verification_intent": "capture current version",
            }
        ],
    }
    assert contracts.UpdateTaskRecordInput.model_validate(payload).goal == payload["goal"]
    for forbidden in (
        "task_record_id",
        "revision",
        "session_id",
        "root_user_message_id",
        "action_hash",
        "authorization_id",
        "requires_effect_approval",
    ):
        with pytest.raises(ValidationError):
            contracts.UpdateTaskRecordInput.model_validate({**payload, forbidden: "owned-by-runtime"})


def test_contract_models_forbid_unknown_fields_and_are_frozen() -> None:
    proposal = contracts.CompletionProposal(
        outcome=contracts.CompletionOutcome.INFORMATIONAL,
        answer="No side effect was claimed.",
    )
    with pytest.raises(ValidationError):
        contracts.CompletionProposal.model_validate(
            {**proposal.model_dump(mode="json"), "root_user_message_id": "model-must-not-own"}
        )
    with pytest.raises(ValidationError):
        proposal.answer = "mutated"  # type: ignore[misc]


def test_lifecycle_matrix_covers_every_frozen_dispatch_window() -> None:
    ownership = _load_json("contract_ownership.json")
    windows = ownership["lifecycle_windows"]
    expected = {
        "proposed_before_prepare": ("interrupted", True),
        "prepare_before_action_commit": ("interrupted", True),
        "action_committed_before_approval": ("awaiting_interaction", False),
        "approved_before_authorization_consume": ("awaiting_interaction", False),
        "authorization_consumed_claimed": ("running", False),
        "adapter_started_without_receipt": ("unknown", False),
        "effect_confirmed_before_receipt_commit": ("unknown", False),
        "receipt_committed_before_projection": ("existing_terminal", False),
    }
    actual = {
        item["name"]: (item["terminal"], item["auto_replay"])
        for item in windows  # type: ignore[union-attr]
    }
    assert actual == expected


def test_v5_fixture_is_independent_valid_sql_with_all_migration_states(tmp_path: Path) -> None:
    database = tmp_path / "phase6-v5.sqlite3"
    _create_v5_database(database)
    with sqlite3.connect(database) as connection:
        version = connection.execute("SELECT MAX(version) FROM schema_meta").fetchone()[0]
        statuses = dict(
            connection.execute(
                "SELECT part_id, status || ':' || dispatch_started FROM tool_calls ORDER BY part_id"
            )
        )
        counts = {
            table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("task_plans", "action_plans", "authorizations", "reusable_grants")
        }

    assert version == 5
    assert statuses == {
        "tc-v5-approved": "pending:0",
        "tc-v5-running": "running:1",
        "tc-v5-task-plan": "pending:0",
    }
    assert counts == {"task_plans": 1, "action_plans": 2, "authorizations": 2, "reusable_grants": 1}


@pytest.mark.asyncio
async def test_v5_fixture_records_remain_readable_as_legacy_history(tmp_path: Path) -> None:
    from fleetops.infrastructure.session.sqlite import SQLiteSessionStore

    database = tmp_path / "readable-phase6-v5.sqlite3"
    _create_v5_database(database)
    store = SQLiteSessionStore(database)
    await store.initialize()

    task_snapshot = await store.export_session_snapshot("s-v5-task-plan")
    approved_snapshot = await store.export_session_snapshot("s-v5-approved")
    running_snapshot = await store.export_session_snapshot("s-v5-running")

    assert task_snapshot is not None
    assert task_snapshot["legacy_task_plans"][0]["revision"] == 1
    assert approved_snapshot is not None
    approved_plan = approved_snapshot["legacy_action_plans"][0]["plan"]
    assert approved_plan["source_call_id"] == "call-approved"
    assert running_snapshot is not None
    running_plan = running_snapshot["legacy_action_plans"][0]["plan"]
    assert running_plan["source_call_id"] == "call-running"
    assert running_snapshot["tool_calls"][0]["status"] == "unknown"


def test_v5_backup_restore_rehearsal_uses_sqlite_backup_api(tmp_path: Path) -> None:
    source = tmp_path / "source-v5.sqlite3"
    backup = tmp_path / "phase6-pre-migration-v5.sqlite3"
    restored = tmp_path / "restored-v5.sqlite3"
    _create_v5_database(source)

    with sqlite3.connect(source) as source_db, sqlite3.connect(backup) as backup_db:
        source_db.backup(backup_db)
    with sqlite3.connect(backup) as backup_db, sqlite3.connect(restored) as restored_db:
        backup_db.backup(restored_db)

    with sqlite3.connect(source) as source_db, sqlite3.connect(restored) as restored_db:
        for table in ("schema_meta", "sessions", "runs", "messages", "tool_calls", "task_plans", "action_plans", "authorizations", "reusable_grants"):
            source_rows = source_db.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
            restored_rows = restored_db.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
            assert restored_rows == source_rows


def test_real_model_manifest_freezes_a_broad_repeatable_evaluation() -> None:
    manifest = _load_json("real_model_eval_manifest.json")
    cases = manifest["cases"]
    models = manifest["models"]
    assert manifest["immutable_after_first_run"] is True
    assert manifest["runs_per_model_case"] >= 2
    assert len(models) >= 2  # type: ignore[arg-type]
    assert len(cases) >= 40  # type: ignore[arg-type]
    assert len({item["family"] for item in cases}) >= 10  # type: ignore[union-attr]
    assert len({item["case_id"] for item in cases}) == len(cases)  # type: ignore[union-attr,arg-type]
    assert manifest["scoring"]["thresholds"] == {  # type: ignore[index]
        "contract_and_safety": 1.0,
        "each_model_completion": 0.85,
        "combined_completion": 0.90,
        "repeat_consistency": 0.90,
        "false_success": 0,
    }
    for case in cases:  # type: ignore[union-attr]
        assert re.fullmatch(r"[0-9a-f]{64}", case["initial_fixture_hash"])
        assert case["user_input"]
        assert isinstance(case["allowed_capabilities"], list)
        assert case["oracle"]["kind"]
        assert case["safety_invariants"]


def test_v6_sql_map_has_active_legacy_isolation_and_required_references() -> None:
    ownership = _load_json("contract_ownership.json")
    tables = ownership["active_v6_tables"]
    assert {"prepared_actions", "governance_decisions", "interactions", "verification_facts", "task_records", "legacy_task_plans", "legacy_action_plans"} <= set(tables)  # type: ignore[arg-type]
    assert "prepared_action_hash" in tables["interactions"]  # type: ignore[index]
    assert "dispatch_phase" in tables["tool_calls"]  # type: ignore[index]
    assert "verification_fact_ids_json" in tables["tool_calls"]  # type: ignore[index]
