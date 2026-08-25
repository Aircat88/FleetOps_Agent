from __future__ import annotations

from pathlib import Path
import sqlite3

import pytest


ROOT = Path(__file__).resolve().parents[3]
V5_SQL = ROOT / "tests" / "fixtures" / "phase6" / "v5_lifecycle_fixture.sql"
RED = pytest.mark.xfail(
    strict=True,
    reason="Phase 6 Batch 0 migration/recovery red gate",
)


def _create_v5(path: Path) -> None:
    with sqlite3.connect(path) as connection:
        connection.executescript(V5_SQL.read_text(encoding="utf-8"))


@pytest.mark.asyncio
async def test_v5_to_current_schema_preserves_recovery_and_creates_legacy_projects(tmp_path: Path) -> None:
    from fleetops.infrastructure.session.sqlite import SCHEMA_VERSION, SQLiteSessionStore

    database = tmp_path / "migration-input-v5.sqlite3"
    _create_v5(database)
    store = SQLiteSessionStore(database)
    await store.initialize()
    with sqlite3.connect(database) as connection:
        version = connection.execute("SELECT MAX(version) FROM schema_meta").fetchone()[0]
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        calls = dict(
            connection.execute(
                "SELECT part_id, status FROM tool_calls ORDER BY part_id"
            )
        )
        grants = dict(connection.execute("SELECT grant_id, status FROM reusable_grants"))
        sessions = connection.execute(
            "SELECT session_id, actor_id, workspace_root, project_id FROM sessions ORDER BY session_id"
        ).fetchall()
        projects = connection.execute(
            "SELECT project_id, actor_id, workspace_root, status FROM projects ORDER BY project_id"
        ).fetchall()
        scopes = {
            row[0]
            for row in connection.execute(
                "SELECT DISTINCT scope_kind FROM skill_enablements"
            )
        }

    assert SCHEMA_VERSION == version == 19
    assert {
        "prepared_actions",
        "governance_decisions",
        "interactions",
        "verification_facts",
        "task_records",
        "legacy_task_plans",
        "legacy_action_plans",
    } <= tables
    assert calls["tc-v5-task-plan"] == "interrupted"
    assert calls["tc-v5-approved"] == "interrupted"
    assert calls["tc-v5-running"] == "unknown"
    assert grants["grant-v5"] == "revoked"
    assert len(projects) == len(sessions) == 3
    assert {row[3] for row in sessions} == {row[0] for row in projects}
    assert all(row[0].startswith("p-legacy-") and row[3] == "active" for row in projects)
    assert scopes <= {"global", "project"}


@pytest.mark.asyncio
async def test_current_empty_initialize_and_repeat_initialize_are_idempotent(tmp_path: Path) -> None:
    from fleetops.infrastructure.session.sqlite import SCHEMA_VERSION, SQLiteSessionStore

    database = tmp_path / "empty-v6.sqlite3"
    store = SQLiteSessionStore(database)
    await store.initialize()
    await store.initialize()
    with sqlite3.connect(database) as connection:
        versions = connection.execute(
            "SELECT version, COUNT(*) FROM schema_meta GROUP BY version ORDER BY version"
        ).fetchall()
    assert SCHEMA_VERSION == 19
    assert versions == [
        (1, 1), (2, 1), (3, 1), (4, 1), (5, 1), (6, 1), (7, 1), (8, 1), (9, 1),
        (10, 1), (11, 1), (12, 1), (13, 1), (14, 1), (15, 1), (16, 1),
        (17, 1), (18, 1), (19, 1),
    ]


@pytest.mark.parametrize("corruption", ["invalid_json", "duplicate_call_identity", "missing_action"])
@pytest.mark.asyncio
async def test_v6_migration_fails_closed_and_leaves_v5_source_on_corruption(
    tmp_path: Path, corruption: str
) -> None:
    from fleetops.infrastructure.session.sqlite import SessionStoreSchemaError, SQLiteSessionStore

    database = tmp_path / f"corrupt-{corruption}-v5.sqlite3"
    _create_v5(database)
    with sqlite3.connect(database) as connection:
        if corruption == "invalid_json":
            connection.execute(
                "UPDATE action_plans SET plan_json='{' WHERE action_plan_id='ap-v5-approved'"
            )
        elif corruption == "missing_action":
            connection.execute(
                "DELETE FROM action_plans WHERE action_plan_id='ap-v5-approved'"
            )
        else:
            connection.execute(
                "INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "m-v5-duplicate",
                    "s-v5-approved",
                    "r-v5-approved",
                    2,
                    "assistant",
                    "tool_calls",
                    None,
                    "{}",
                    None,
                    None,
                    None,
                    "2026-08-12T00:00:01+00:00",
                ),
            )
            connection.execute(
                "INSERT INTO tool_calls SELECT 'tc-v5-duplicate', session_id, source_run_id, "
                "'m-v5-duplicate', source_call_id, tool_name, arguments_json, arguments_digest, "
                "status, effect_kind, dispatch_started, operation_run_id, operation_call_id, "
                "task_plan_id, task_plan_revision, action_plan_id, action_plan_hash, approval_id, "
                "authorization_id, grant_id, result_json, error_json, artifact_ids_json, created_at, "
                "started_at, completed_at, record_revision FROM tool_calls "
                "WHERE part_id='tc-v5-approved'"
            )
        connection.commit()

    with pytest.raises(SessionStoreSchemaError):
        await SQLiteSessionStore(database).initialize()
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT MAX(version) FROM schema_meta").fetchone()[0] == 5


def test_v6_migration_has_backup_and_restore_entry_points() -> None:
    from fleetops.infrastructure.session.sqlite import SQLiteSessionStore

    assert hasattr(SQLiteSessionStore, "create_migration_backup")
    assert hasattr(SQLiteSessionStore, "restore_migration_backup")
    assert hasattr(SQLiteSessionStore, "_migration_6")
    assert hasattr(SQLiteSessionStore, "_migration_7")


@pytest.mark.parametrize(
    ("window", "expected"),
    [
        ("proposed_before_prepare", "interrupted"),
        ("prepare_before_action_commit", "interrupted"),
        ("action_committed_before_approval", "awaiting_interaction"),
        ("approved_before_authorization_consume", "awaiting_interaction"),
        ("authorization_consumed_claimed", "running"),
        ("adapter_started_without_receipt", "unknown"),
        ("effect_confirmed_before_receipt_commit", "unknown"),
        ("receipt_committed_before_projection", "existing_terminal"),
    ],
)
def test_recovery_service_implements_every_frozen_window(window: str, expected: str) -> None:
    from fleetops.agents.fleetops.recovery_service import RECOVERY_MATRIX

    assert RECOVERY_MATRIX[window].terminal == expected


def test_interaction_reply_is_single_cas_with_actor_session_ttl_and_hash_checks() -> None:
    from fleetops.application.services.interaction_service import InteractionService

    required = {
        "expected_record_revision",
        "actor_id",
        "session_id",
        "prepared_action_hash",
        "now",
    }
    assert required <= set(InteractionService.reply.__annotations__)
