from __future__ import annotations

import sqlite3

import pytest

from fleetops.infrastructure.credentials.model_secret_store import ModelSecretStore
from fleetops.infrastructure.session.sqlite import SQLiteSessionStore
from fleetops.model_configuration.service import (
    ModelConfigurationError,
    ModelConfigurationService,
    ModelRuntimeRegistry,
)


@pytest.mark.asyncio
async def test_registry_is_persistent_and_idempotent(tmp_path) -> None:
    database = tmp_path / "fleetops-data" / "sessions.sqlite3"
    await SQLiteSessionStore(database).initialize()
    registry = ModelRuntimeRegistry()
    service = ModelConfigurationService(
        database, ModelSecretStore(tmp_path / "fleetops-data" / "credentials"), registry,
    )
    await service.initialize(legacy_env_path=tmp_path / "missing.env")

    initial = await service.provider_catalog()
    assert [item["display_name"] for item in initial["providers"]] == ["OpenAI", "DeepSeek", "BurnCloud"]
    assert initial["state"]["state"] == "unconfigured"

    created = await service.create_provider({
        "operation_id": "operation-create-local", "expected_revision": 0,
        "provider_id": "local-openai", "display_name": "Local OpenAI Compatible",
        "base_url": "http://127.0.0.1:11434/v1", "auth_mode": "none",
    })
    assert created["provider_id"] == "local-openai"
    # Replaying a completed operation is a safe read, not a second insert.
    assert await service.create_provider({
        "operation_id": "operation-create-local", "expected_revision": 0,
        "provider_id": "different-id", "display_name": "Ignored",
        "base_url": "http://127.0.0.1:11434/v1", "auth_mode": "none",
    }) == created

    catalog = await service.provider_catalog()
    provider = next(item for item in catalog["providers"] if item["provider_id"] == "local-openai")
    profile = await service.create_profile("local-openai", {
        "operation_id": "operation-create-profile", "expected_revision": provider["revision"],
        "profile_id": "profile-local-chat", "display_name": "Local Chat",
        "request_model_id": "qwen2.5", "kind": "chat", "enabled": True,
    })
    assert profile["profile_id"] == "profile-local-chat"
    directory = await service.directory()
    assert directory["state"] == "ready"
    assert directory["providers"][0]["models"][0]["profile_id"] == "profile-local-chat"
    assert registry.default_profile_id == "profile-local-chat"
    assert registry["profile-local-chat"].model_id == "profile-local-chat"

    with pytest.raises(ModelConfigurationError, match="Configuration was changed"):
        await service.update_provider("local-openai", {
            "operation_id": "operation-stale", "expected_revision": 0,
            "display_name": "Stale", "base_url": "http://127.0.0.1:11434/v1",
            "auth_mode": "none",
        })


@pytest.mark.asyncio
async def test_api_key_is_readable_in_authenticated_catalog_but_not_registry_sqlite(tmp_path) -> None:
    database = tmp_path / "fleetops-data" / "sessions.sqlite3"
    await SQLiteSessionStore(database).initialize()
    service = ModelConfigurationService(
        database, ModelSecretStore(tmp_path / "fleetops-data" / "credentials"), ModelRuntimeRegistry(),
    )
    await service.initialize(legacy_env_path=tmp_path / "missing.env")
    key = "phase11-secret-must-not-enter-sqlite"
    result = await service.create_provider({
        "operation_id": "operation-create-keyed", "expected_revision": 0,
        "provider_id": "keyed-provider", "display_name": "Keyed",
        "base_url": "https://models.example.test/v1", "auth_mode": "api_key", "api_key": key,
    })
    assert key not in repr(result)
    catalog = await service.provider_catalog()
    provider = next(item for item in catalog["providers"] if item["provider_id"] == "keyed-provider")
    assert provider["api_key"] == key
    assert provider["credential"]["readable"] is True
    with sqlite3.connect(database) as connection:
        dump = "\n".join("|".join(str(value) for value in row) for row in connection.execute("SELECT * FROM model_providers"))
    assert key not in dump


@pytest.mark.asyncio
async def test_upgrade_repairs_an_unreadable_initial_provider_dpapi_record_once(tmp_path) -> None:
    data_root = tmp_path / "fleetops-data"
    database = data_root / "sessions.sqlite3"
    env_path = tmp_path / ".env"
    env_path.write_text(
        "\n".join((
            "FLEETOPS_LLM_PROVIDER=openai",
            "FLEETOPS_LLM_BASE_URL=https://models.example.test/v1",
            "FLEETOPS_LLM_MODEL=test-chat",
            "FLEETOPS_LLM_API_KEY=legacy-repair-key",
        )),
        encoding="utf-8",
    )
    await SQLiteSessionStore(database).initialize()
    secrets = ModelSecretStore(data_root / "credentials")
    original = ModelConfigurationService(database, secrets, ModelRuntimeRegistry())
    await original.initialize(legacy_env_path=tmp_path / "missing.env")
    await original.save_configuration("openai", {
        "operation_id": "operation-configure-initial-openai",
        "expected_revision": 1,
        "display_name": "OpenAI",
        "base_url": "https://models.example.test/v1",
        "auth_mode": "api_key",
        "api_key": "legacy-repair-key",
        "enabled": True,
        "models": [{
            "display_name": "Test chat", "request_model_id": "test-chat",
            "kind": "chat", "enabled": True, "is_default": True,
        }],
        "removed_models": [],
    })
    credential_file = next((data_root / "credentials" / "model-credentials").glob("*.dpapi"))
    credential_file.write_bytes(b"unreadable-old-logon-context")
    with sqlite3.connect(database) as connection:
        connection.execute("DELETE FROM model_config_migrations WHERE migration_version=3")
        connection.commit()

    restored = ModelConfigurationService(database, secrets, ModelRuntimeRegistry())
    await restored.initialize(legacy_env_path=env_path)
    provider = next(
        item for item in (await restored.provider_catalog())["providers"]
        if item["provider_id"] == "openai"
    )
    assert provider["api_key"] == "legacy-repair-key"
    assert provider["credential"]["readable"] is True
    assert (await restored.directory())["state"] == "ready"
    with sqlite3.connect(database) as connection:
        migration = connection.execute(
            "SELECT result,source_summary FROM model_config_migrations WHERE migration_version=3"
        ).fetchone()
    assert migration == ("completed", "legacy_dpapi_repaired=1")


@pytest.mark.asyncio
async def test_default_selection_run_snapshot_and_active_run_archive_guard(tmp_path) -> None:
    database = tmp_path / "fleetops-data" / "sessions.sqlite3"
    await SQLiteSessionStore(database).initialize()
    service = ModelConfigurationService(
        database, ModelSecretStore(tmp_path / "fleetops-data" / "credentials"), ModelRuntimeRegistry(),
    )
    await service.initialize(legacy_env_path=tmp_path / "missing.env")
    await service.create_provider({
        "operation_id": "operation-create-snapshot-provider", "expected_revision": 0,
        "provider_id": "snapshot-local", "display_name": "Snapshot local",
        "base_url": "http://127.0.0.1:11434/v1", "auth_mode": "none",
    })
    catalog = await service.provider_catalog()
    provider = next(item for item in catalog["providers"] if item["provider_id"] == "snapshot-local")
    await service.create_profile("snapshot-local", {
        "operation_id": "operation-create-snapshot-profile", "expected_revision": provider["revision"],
        "profile_id": "profile-snapshot", "display_name": "Snapshot chat",
        "request_model_id": "qwen2.5", "kind": "chat", "enabled": True, "is_default": True,
    })
    assert (await service.directory())["default_chat_profile_id"] == "profile-snapshot"

    # A real run row is normally created by the coordinator. This fixture only
    # supplies its durable parent so the model service can snapshot it directly.
    with sqlite3.connect(database) as connection:
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute(
            """INSERT INTO runs(run_id,session_id,trigger,status,model_id,agent_snapshot_json,
            workflow_snapshot_json,prompt_snapshot_json,toolset_snapshot_json,policy_snapshot_json,started_at)
            VALUES ('r-model-snapshot','s-fixture','test','running','profile-snapshot','{}','{}','{}','{}','{}','2026-08-27T00:00:00+00:00')"""
        )
        connection.commit()
    await service.record_run_snapshot("r-model-snapshot", "profile-snapshot")
    with sqlite3.connect(database) as connection:
        snapshot = connection.execute(
            "SELECT profile_id,request_model_id,endpoint_summary FROM run_model_snapshots WHERE run_id='r-model-snapshot'"
        ).fetchone()
    assert snapshot == ("profile-snapshot", "qwen2.5", "http://127.0.0.1:11434")
    with pytest.raises(ModelConfigurationError, match="running session"):
        await service.archive_profile("profile-snapshot", {
            "operation_id": "operation-archive-active", "expected_revision": 1,
        })


@pytest.mark.asyncio
async def test_connection_checks_reject_non_loopback_private_targets(tmp_path) -> None:
    database = tmp_path / "fleetops-data" / "sessions.sqlite3"
    await SQLiteSessionStore(database).initialize()
    service = ModelConfigurationService(
        database, ModelSecretStore(tmp_path / "fleetops-data" / "credentials"), ModelRuntimeRegistry(),
    )
    await service.initialize(legacy_env_path=tmp_path / "missing.env")
    await service.create_provider({
        "operation_id": "operation-create-private-target", "expected_revision": 0,
        "provider_id": "private-target", "display_name": "Private target",
        "base_url": "http://192.168.1.10/v1", "auth_mode": "none",
    })
    with pytest.raises(ModelConfigurationError, match="public hosts or loopback"):
        await service.test("private-target", {})


@pytest.mark.asyncio
async def test_provider_editor_snapshot_is_atomic_and_supports_embedding_models(tmp_path) -> None:
    database = tmp_path / "fleetops-data" / "sessions.sqlite3"
    await SQLiteSessionStore(database).initialize()
    service = ModelConfigurationService(
        database, ModelSecretStore(tmp_path / "fleetops-data" / "credentials"), ModelRuntimeRegistry(),
    )
    await service.initialize(legacy_env_path=tmp_path / "missing.env")

    created = await service.save_configuration(None, {
        "operation_id": "operation-save-complete-provider",
        "expected_revision": 0,
        "provider_id": "complete-provider",
        "display_name": "Complete provider",
        "base_url": "http://127.0.0.1:11434/v1",
        "auth_mode": "none",
        "enabled": True,
        "models": [
            {
                "display_name": "Chat model",
                "request_model_id": "chat-model",
                "kind": "chat",
                "enabled": True,
                "is_default": True,
                "capabilities": {
                    "timeout_seconds": 45,
                    "context_window_tokens": 128000,
                    "max_output_tokens": 8192,
                    "tool_calling": True,
                },
            },
            {
                "display_name": "Embedding model",
                "request_model_id": "embedding-model",
                "kind": "embedding",
                "enabled": True,
                "is_default": True,
                "capabilities": {
                    "timeout_seconds": 30,
                    "context_window_tokens": 8192,
                    "embedding_dimension": 3072,
                },
            },
        ],
        "removed_models": [],
    })
    assert len(created["created_profile_ids"]) == 2

    catalog = await service.provider_catalog()
    provider = next(item for item in catalog["providers"] if item["provider_id"] == "complete-provider")
    chat = next(item for item in provider["models"] if item["kind"] == "chat")
    embedding = next(item for item in provider["models"] if item["kind"] == "embedding")
    assert provider["enabled"] is True
    assert chat["capabilities"]["context_window_tokens"] == 128000
    assert embedding["capabilities"]["embedding_dimension"] == 3072
    assert embedding["is_pending_embedding"] is True
    assert [item["profile_id"] for item in (await service.directory())["providers"][0]["models"]] == [chat["profile_id"]]

    await service.save_configuration("complete-provider", {
        "operation_id": "operation-disable-complete-provider",
        "expected_revision": provider["revision"],
        "display_name": "Complete provider",
        "base_url": "http://127.0.0.1:11434/v1",
        "auth_mode": "none",
        "enabled": False,
        "models": [
            {
                "profile_id": model["profile_id"],
                "expected_revision": model["revision"],
                "display_name": model["display_name"],
                "request_model_id": model["request_model_id"],
                "kind": model["kind"],
                "enabled": model["enabled"],
                "is_default": model["is_default"] if model["kind"] == "chat" else model["is_pending_embedding"],
                "capabilities": model["capabilities"],
            }
            for model in provider["models"]
        ],
        "removed_models": [],
    })
    disabled_catalog = await service.provider_catalog()
    disabled = next(item for item in disabled_catalog["providers"] if item["provider_id"] == "complete-provider")
    assert disabled["enabled"] is False
    assert (await service.directory())["providers"] == []

    original_name = disabled["display_name"]
    models = disabled["models"]
    with pytest.raises(ModelConfigurationError, match="Configuration was changed"):
        await service.save_configuration("complete-provider", {
            "operation_id": "operation-atomic-rollback",
            "expected_revision": disabled["revision"],
            "display_name": "This must roll back",
            "base_url": "http://127.0.0.1:11434/v1",
            "auth_mode": "none",
            "enabled": True,
            "models": [{
                "profile_id": models[0]["profile_id"],
                "expected_revision": models[0]["revision"],
                "display_name": "Also rolls back",
                "request_model_id": models[0]["request_model_id"],
                "kind": models[0]["kind"],
                "enabled": True,
                "capabilities": models[0]["capabilities"],
            }],
            "removed_models": [{
                "profile_id": models[1]["profile_id"],
                "expected_revision": 999,
            }],
        })
    after_failure = await service.provider_catalog()
    rolled_back = next(item for item in after_failure["providers"] if item["provider_id"] == "complete-provider")
    assert rolled_back["display_name"] == original_name
    assert rolled_back["enabled"] is False
    assert all(model["display_name"] != "Also rolls back" for model in rolled_back["models"])


@pytest.mark.asyncio
async def test_unreadable_provider_secret_degrades_only_that_provider(tmp_path) -> None:
    data_root = tmp_path / "fleetops-data"
    database = data_root / "sessions.sqlite3"
    await SQLiteSessionStore(database).initialize()
    secrets = ModelSecretStore(data_root / "credentials")
    service = ModelConfigurationService(database, secrets, ModelRuntimeRegistry())
    await service.initialize(legacy_env_path=tmp_path / "missing.env")
    await service.create_provider({
        "operation_id": "operation-create-corrupt-key",
        "expected_revision": 0,
        "provider_id": "corrupt-key-provider",
        "display_name": "Corrupt key provider",
        "base_url": "http://127.0.0.1:11434/v1",
        "auth_mode": "api_key",
        "api_key": "temporary-test-key",
    })
    provider = next(
        item for item in (await service.provider_catalog())["providers"]
        if item["provider_id"] == "corrupt-key-provider"
    )
    await service.create_profile("corrupt-key-provider", {
        "operation_id": "operation-create-corrupt-key-model",
        "expected_revision": provider["revision"],
        "display_name": "Unavailable chat",
        "request_model_id": "unavailable-chat",
        "kind": "chat",
        "enabled": True,
    })
    credential_file = next((data_root / "credentials" / "model-credentials").glob("*.dpapi"))
    credential_file.write_bytes(b"not-a-dpapi-payload")

    restored_registry = ModelRuntimeRegistry()
    restored = ModelConfigurationService(database, secrets, restored_registry)
    await restored.initialize(legacy_env_path=tmp_path / "missing.env")
    assert restored_registry.snapshot.state == "unconfigured"
    assert restored_registry.snapshot.directory == ()
    with pytest.raises(ModelConfigurationError, match="cannot be read"):
        await restored.test("corrupt-key-provider", {})
    provider = next(
        item for item in (await restored.provider_catalog())["providers"]
        if item["provider_id"] == "corrupt-key-provider"
    )
    assert provider["api_key"] is None
    assert provider["credential"]["readable"] is False
