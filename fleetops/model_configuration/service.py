"""Local model registry, one-time legacy import, and runtime publication."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
from pathlib import Path
import sqlite3
from types import MappingProxyType
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import httpx
from dotenv import dotenv_values

from fleetops.config.llm import LLMProfile, LLMSettings
from fleetops.bootstrap.runtime import build_llm_client
from fleetops.infrastructure.credentials.model_secret_store import ModelSecretRef, ModelSecretStore
from fleetops.llm.client import LLMClient
from fleetops.llm.types import ModelCapabilities


ModelKind = Literal["chat", "embedding"]
AuthMode = Literal["api_key", "none"]


class ModelConfigurationError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class ProviderRecord:
    provider_id: str
    display_name: str
    protocol: str
    base_url: str | None
    auth_mode: AuthMode
    credential_ref: str | None
    credential_version: int | None
    status: str
    origin: str
    revision: int
    last_test: dict[str, object] | None

    @property
    def configured(self) -> bool:
        return self.base_url is not None and (
            self.auth_mode == "none" or self.credential_ref is not None
        )

    @property
    def enabled(self) -> bool:
        return self.status == "active"

    def payload(
        self,
        profiles: tuple["ProfileRecord", ...],
        *,
        api_key: str | None = None,
        credential_readable: bool = True,
    ) -> dict[str, object]:
        return {
            "provider_id": self.provider_id,
            "display_name": self.display_name,
            "protocol": self.protocol,
            "base_url": self.base_url,
            "auth_mode": self.auth_mode,
            "enabled": self.enabled,
            "credential": {
                "configured": self.credential_ref is not None,
                "writable": True,
                "readable": credential_readable,
                "source": "managed" if self.credential_ref else None,
            },
            "api_key": api_key,
            "status": self.status,
            "origin": self.origin,
            "revision": self.revision,
            "last_test": self.last_test,
            "models": [item.payload() for item in profiles],
        }


@dataclass(frozen=True, slots=True)
class ProfileRecord:
    profile_id: str
    provider_id: str
    kind: ModelKind
    display_name: str
    request_model_id: str
    capabilities: dict[str, object]
    enabled: bool
    is_default: bool
    status: str
    origin: str
    revision: int

    def payload(self) -> dict[str, object]:
        return {
            "profile_id": self.profile_id,
            "provider_id": self.provider_id,
            "kind": self.kind,
            "display_name": self.display_name,
            "request_model_id": self.request_model_id,
            "capabilities": self.capabilities,
            "enabled": self.enabled,
            "is_default": self.is_default,
            "status": self.status,
            "origin": self.origin,
            "revision": self.revision,
        }


@dataclass(frozen=True, slots=True)
class RegistrySnapshot:
    clients: Mapping[str, LLMClient]
    profiles: tuple[LLMProfile, ...]
    directory: tuple[dict[str, object], ...]
    default_chat_profile_id: str | None
    state: str
    revision: int


@dataclass(frozen=True, slots=True)
class EmbeddingRuntimeProfile:
    profile_id: str
    provider_id: str
    model: str
    base_url: str
    api_key: str
    timeout_seconds: float
    dimension: int
    revision: int


class _UnconfiguredLLM:
    @property
    def model_id(self) -> str:
        return "__model_configuration_required__"

    @property
    def capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(False, False, True)

    def stream(self, _request):
        raise ModelConfigurationError(
            "model_configuration_required", "A model provider must be configured first"
        )


class ModelRuntimeRegistry(Mapping[str, LLMClient]):
    """Copy-on-write client directory; active Runs retain their resolved client."""

    def __init__(self) -> None:
        self._snapshot = RegistrySnapshot(
            clients=MappingProxyType({}), profiles=(), directory=(),
            default_chat_profile_id=None, state="unconfigured", revision=0,
        )

    def __getitem__(self, key: str) -> LLMClient:
        return self._snapshot.clients[key]

    def __iter__(self):
        return iter(self._snapshot.clients)

    def __len__(self) -> int:
        return len(self._snapshot.clients)

    @property
    def snapshot(self) -> RegistrySnapshot:
        return self._snapshot

    @property
    def profiles(self) -> tuple[LLMProfile, ...]:
        return self._snapshot.profiles

    @property
    def default_profile_id(self) -> str | None:
        return self._snapshot.default_chat_profile_id

    def is_routable_chat_profile(self, profile_id: str) -> bool:
        return profile_id in self._snapshot.clients

    def publish(self, snapshot: RegistrySnapshot) -> None:
        self._snapshot = snapshot

    @staticmethod
    def unconfigured_client() -> LLMClient:
        return _UnconfiguredLLM()


class ModelConfigurationService:
    """The single owner of provider persistence, credentials, and publication."""

    def __init__(
        self,
        db_path: Path,
        secret_store: ModelSecretStore,
        registry: ModelRuntimeRegistry,
        *,
        on_publish: Callable[[RegistrySnapshot], None] | None = None,
        on_redaction_update: Callable[[tuple[str, ...]], None] | None = None,
    ) -> None:
        self._path = Path(db_path).expanduser().resolve()
        self._secrets = secret_store
        self._registry = registry
        self._on_publish = on_publish
        self._on_redaction_update = on_redaction_update
        self._lock = asyncio.Lock()

    async def initialize(self, *, legacy_env_path: Path | None = None) -> None:
        async with self._lock:
            await asyncio.to_thread(self._ensure_database_sync)
            await self._migrate_legacy_env(legacy_env_path)
            await self._repair_unreadable_legacy_credentials(legacy_env_path)
            await self._publish_current()

    def set_publish_listener(self, listener: Callable[[RegistrySnapshot], None] | None) -> None:
        self._on_publish = listener

    def set_redaction_listener(self, listener: Callable[[tuple[str, ...]], None] | None) -> None:
        self._on_redaction_update = listener

    async def refresh_runtime(self) -> None:
        async with self._lock:
            await self._publish_current()

    async def record_run_snapshot(self, run_id: str, profile_id: str) -> None:
        """Persist the provider/profile view selected by a claimed Run."""

        await asyncio.to_thread(self._record_run_snapshot_sync, run_id, profile_id)

    async def provider_catalog(self) -> dict[str, object]:
        providers, profiles, state = await asyncio.to_thread(self._read_catalog_sync)
        providers = tuple(item for item in providers if item.status != "archived")
        profiles = tuple(item for item in profiles if item.status != "archived")
        grouped = {
            provider.provider_id: tuple(
                item for item in profiles if item.provider_id == provider.provider_id
            )
            for provider in providers
        }
        credentials: dict[str, tuple[str | None, bool]] = {}
        for provider in providers:
            if provider.auth_mode != "api_key" or not provider.credential_ref or not provider.credential_version:
                credentials[provider.provider_id] = (None, True)
                continue
            try:
                credentials[provider.provider_id] = (
                    await self._secrets.resolve(
                        ModelSecretRef(provider.credential_ref, provider.credential_version)
                    ),
                    True,
                )
            except (KeyError, OSError, RuntimeError):
                credentials[provider.provider_id] = (None, False)
        return {
            "providers": [
                {
                    **provider.payload(
                        grouped[provider.provider_id],
                        api_key=credentials[provider.provider_id][0],
                        credential_readable=credentials[provider.provider_id][1],
                    ),
                    "models": [
                        {
                            **profile.payload(),
                            "is_active_embedding": profile.profile_id == state["active_embedding_profile_id"],
                            "is_pending_embedding": profile.profile_id == state["pending_embedding_profile_id"],
                        }
                        for profile in grouped[provider.provider_id]
                    ],
                }
                for provider in providers
            ],
            "state": state,
        }

    async def directory(self) -> dict[str, object]:
        current = self._registry.snapshot
        return {
            "directory_revision": current.revision,
            "state": current.state,
            "providers": list(current.directory),
            "default_chat_profile_id": current.default_chat_profile_id,
        }

    async def state(self) -> dict[str, object]:
        current = self._registry.snapshot
        _, _, state = await asyncio.to_thread(self._read_catalog_sync)
        return {
            "state": current.state,
            "directory_revision": current.revision,
            "default_chat_profile_id": current.default_chat_profile_id,
            "active_embedding_profile_id": state["active_embedding_profile_id"],
            "pending_embedding_profile_id": state["pending_embedding_profile_id"],
        }

    async def embedding_runtime_profile(self, profile_id: str) -> EmbeddingRuntimeProfile:
        providers, profiles, _ = await asyncio.to_thread(self._read_catalog_sync)
        profile = next((item for item in profiles if item.profile_id == profile_id), None)
        if profile is None or profile.kind != "embedding" or profile.status != "active" or not profile.enabled:
            raise ModelConfigurationError("embedding_profile_unavailable", "Embedding profile is unavailable")
        provider = next((item for item in providers if item.provider_id == profile.provider_id), None)
        if provider is None or provider.status != "active" or not provider.base_url:
            raise ModelConfigurationError("embedding_provider_unavailable", "Embedding provider is unavailable")
        api_key = ""
        if provider.auth_mode == "api_key":
            if not provider.credential_ref or not provider.credential_version:
                raise ModelConfigurationError("api_key_required", "An API key is required for this provider")
            try:
                api_key = await self._secrets.resolve(
                    ModelSecretRef(provider.credential_ref, provider.credential_version)
                )
            except (KeyError, OSError, RuntimeError) as exc:
                raise ModelConfigurationError("credential_unavailable", "The stored API key cannot be read") from exc
        return EmbeddingRuntimeProfile(
            profile_id=profile.profile_id,
            provider_id=provider.provider_id,
            model=profile.request_model_id,
            base_url=provider.base_url,
            api_key=api_key,
            timeout_seconds=float(profile.capabilities["timeout_seconds"]),
            dimension=int(profile.capabilities["embedding_dimension"]),
            revision=profile.revision,
        )

    async def select_pending_embedding(
        self, profile_id: str, body: Mapping[str, object]
    ) -> dict[str, object]:
        return await self._mutate("select_pending_embedding", body, provider_id=profile_id)

    async def activate_pending_embedding(
        self, profile_id: str, body: Mapping[str, object]
    ) -> dict[str, object]:
        return await self._mutate("activate_pending_embedding", body, provider_id=profile_id)

    async def create_provider(self, body: Mapping[str, object]) -> dict[str, object]:
        return await self._mutate("create_provider", body, provider_id=None)

    async def update_provider(self, provider_id: str, body: Mapping[str, object]) -> dict[str, object]:
        return await self._mutate("update_provider", body, provider_id=provider_id)

    async def archive_provider(self, provider_id: str, body: Mapping[str, object]) -> dict[str, object]:
        return await self._mutate("archive_provider", body, provider_id=provider_id)

    async def create_profile(self, provider_id: str, body: Mapping[str, object]) -> dict[str, object]:
        return await self._mutate("create_profile", body, provider_id=provider_id)

    async def create_profiles(self, provider_id: str, body: Mapping[str, object]) -> dict[str, object]:
        return await self._mutate("create_profiles", body, provider_id=provider_id)

    async def save_configuration(
        self, provider_id: str | None, body: Mapping[str, object]
    ) -> dict[str, object]:
        """Persist one provider editor snapshot as a single revision-fenced transaction."""
        return await self._mutate("save_configuration", body, provider_id=provider_id)

    async def update_profile(self, profile_id: str, body: Mapping[str, object]) -> dict[str, object]:
        return await self._mutate("update_profile", body, provider_id=profile_id)

    async def archive_profile(self, profile_id: str, body: Mapping[str, object]) -> dict[str, object]:
        return await self._mutate("archive_profile", body, provider_id=profile_id)

    async def discover(self, provider_id: str, body: Mapping[str, object]) -> dict[str, object]:
        provider = await asyncio.to_thread(self._provider_sync, provider_id)
        if provider is None or provider.status == "archived":
            raise ModelConfigurationError("provider_not_found", "Model provider was not found")
        return await self._discover_for_provider(provider, body)

    async def discover_draft(self, body: Mapping[str, object]) -> dict[str, object]:
        return await self._discover_for_provider(_draft_provider(body), body)

    async def _discover_for_provider(self, provider: ProviderRecord, body: Mapping[str, object]) -> dict[str, object]:
        endpoint, api_key = await self._probe_connection(provider, body)
        try:
            async with httpx.AsyncClient(follow_redirects=False, timeout=httpx.Timeout(8.0)) as client:
                response = await client.get(f"{endpoint}/models", headers=_auth_header(api_key))
                response.raise_for_status()
                if len(response.content) > 2 * 1024 * 1024:
                    raise ValueError("response too large")
                raw = response.json()
        except Exception as exc:
            raise ModelConfigurationError("model_discovery_failed", "Model discovery failed") from exc
        models = raw.get("data", []) if isinstance(raw, dict) else []
        return {
            "provider_id": provider.provider_id,
            "models": [
                {"request_model_id": str(item.get("id")), "display_name": str(item.get("id"))}
                for item in models if isinstance(item, dict) and str(item.get("id") or "").strip()
            ],
        }

    async def test(self, provider_id: str, body: Mapping[str, object]) -> dict[str, object]:
        provider = await asyncio.to_thread(self._provider_sync, provider_id)
        if provider is None or provider.status == "archived":
            raise ModelConfigurationError("provider_not_found", "Model provider was not found")
        try:
            result = await self._test_for_provider(provider, body)
        except ModelConfigurationError as exc:
            await asyncio.to_thread(
                self._save_test_result_sync,
                provider_id,
                {"ok": False, "code": exc.code},
            )
            raise
        await asyncio.to_thread(self._save_test_result_sync, provider_id, result)
        return result

    async def test_draft(self, body: Mapping[str, object]) -> dict[str, object]:
        return await self._test_for_provider(_draft_provider(body), body)

    async def _test_for_provider(self, provider: ProviderRecord, body: Mapping[str, object]) -> dict[str, object]:
        endpoint, api_key = await self._probe_connection(provider, body)
        try:
            async with httpx.AsyncClient(follow_redirects=False, timeout=httpx.Timeout(8.0)) as client:
                response = await client.get(f"{endpoint}/models", headers=_auth_header(api_key))
                response.raise_for_status()
        except Exception as exc:
            raise ModelConfigurationError("connection_failed", "Model provider connection failed") from exc
        return {"ok": True, "code": "ok"}

    async def _mutate(self, action: str, body: Mapping[str, object], *, provider_id: str | None) -> dict[str, object]:
        operation_id = _operation_id(body)
        async with self._lock:
            prior = await asyncio.to_thread(self._operation_sync, operation_id)
            if prior is not None:
                await self._publish_current()
                return prior
            new_secret: ModelSecretRef | None = None
            old_secret: ModelSecretRef | None = None
            try:
                if action in {"update_provider", "save_configuration"} and provider_id is not None:
                    current = await asyncio.to_thread(self._provider_sync, provider_id)
                    if current and current.credential_ref and current.credential_version:
                        old_secret = ModelSecretRef(current.credential_ref, current.credential_version)
                if action in {"create_provider", "update_provider", "save_configuration"} and _has_new_api_key(body):
                    new_secret = await self._secrets.put(str(body["api_key"]))
                result = await asyncio.to_thread(
                    self._apply_mutation_sync, action, dict(body), provider_id, operation_id, new_secret
                )
            except Exception:
                if new_secret is not None:
                    try:
                        await self._secrets.remove(new_secret)
                    except OSError:
                        pass
                raise
            # The database operation is committed at this point. Publishing or old
            # secret cleanup must never make the new reference unreachable.
            await self._publish_current()
            if old_secret is not None and (
                new_secret is not None or body.get("auth_mode") == "none"
            ):
                try:
                    await self._secrets.remove(old_secret)
                except OSError:
                    # An unreachable stale credential is safe and can be collected
                    # separately; the active registry already uses the new record.
                    pass
            return result

    async def _publish_current(self) -> None:
        providers, profiles, state = await asyncio.to_thread(self._read_catalog_sync)
        clients: dict[str, LLMClient] = {}
        safe_profiles: list[LLMProfile] = []
        redaction_secrets: list[str] = []
        by_provider = {item.provider_id: item for item in providers}
        default_chat = state["default_chat_profile_id"]
        for profile in profiles:
            provider = by_provider[profile.provider_id]
            is_default = profile.profile_id == default_chat
            safe_profiles.append(LLMProfile(
                profile_id=profile.profile_id,
                model_id=profile.profile_id,
                request_model_id=profile.request_model_id,
                provider_id=provider.provider_id,
                provider_label=provider.display_name,
                label=profile.display_name,
                is_default=is_default,
            ))
            if (
                profile.kind != "chat" or not profile.enabled or profile.status != "active"
                or provider.status != "active" or not provider.configured
            ):
                continue
            api_key = ""
            if provider.auth_mode == "api_key":
                if provider.credential_ref is None or provider.credential_version is None:
                    continue
                try:
                    api_key = await self._secrets.resolve(
                        ModelSecretRef(provider.credential_ref, provider.credential_version)
                    )
                except (KeyError, OSError, RuntimeError):
                    continue
                redaction_secrets.append(api_key)
            try:
                clients[profile.profile_id] = _client_for(provider, profile, api_key)
            except (ValueError, TypeError):
                continue
        default = default_chat if default_chat in clients else next(iter(clients), None)
        active_profiles = {item.profile_id for item in safe_profiles if item.profile_id in clients}
        directory = tuple(
            {
                "provider_id": provider.provider_id,
                "provider_label": provider.display_name,
                "models": [
                    {
                        "profile_id": profile.profile_id,
                        "label": profile.label,
                        "request_model_id": profile.request_model_id,
                        "provider_id": profile.provider_id,
                        "provider_label": profile.provider_label,
                    }
                    for profile in safe_profiles if profile.provider_id == provider.provider_id and profile.profile_id in active_profiles
                ],
            }
            for provider in providers
            if any(profile.provider_id == provider.provider_id and profile.profile_id in active_profiles for profile in safe_profiles)
        )
        configured_state = "ready" if default is not None else "unconfigured"
        revision = int(state["directory_revision"])
        snapshot = RegistrySnapshot(
            clients=MappingProxyType(clients), profiles=tuple(safe_profiles), directory=directory,
            default_chat_profile_id=default, state=configured_state, revision=revision,
        )
        self._registry.publish(snapshot)
        if self._on_publish is not None:
            self._on_publish(snapshot)
        if self._on_redaction_update is not None:
            self._on_redaction_update(tuple(redaction_secrets))

    async def _migrate_legacy_env(self, path: Path | None) -> None:
        needed = await asyncio.to_thread(self._migration_needed_sync)
        if not needed:
            return
        source = path or Path.cwd() / ".env"
        imported = 0
        failure: str | None = None
        try:
            if source.is_file():
                values = dotenv_values(source)
                imported = await self._import_legacy_values(values)
        except Exception:
            failure = "legacy_import_failed"
        await asyncio.to_thread(self._finish_migration_sync, imported, failure)

    async def _repair_unreadable_legacy_credentials(self, path: Path | None) -> None:
        """Repair DPAPI records produced under an obsolete Windows logon context once."""

        if await asyncio.to_thread(self._migration_recorded_sync, 3):
            return
        source = path or Path.cwd() / ".env"
        repaired = 0
        replacements: list[tuple[ProviderRecord, ModelSecretRef]] = []
        try:
            values = dotenv_values(source) if source.is_file() else {}
            legacy_keys = _legacy_provider_keys(values)
            providers, _, _ = await asyncio.to_thread(self._read_catalog_sync)
            for provider in providers:
                if (
                    provider.auth_mode != "api_key"
                    or not provider.credential_ref
                    or not provider.credential_version
                ):
                    continue
                try:
                    await self._secrets.resolve(
                        ModelSecretRef(provider.credential_ref, provider.credential_version)
                    )
                    continue
                except (KeyError, OSError, RuntimeError):
                    pass
                api_key = legacy_keys.get(provider.provider_id)
                if not api_key and provider.base_url:
                    api_key = legacy_keys.get(f"base_url:{_normalize_base_url(provider.base_url)}")
                if not api_key:
                    continue
                replacements.append((provider, await self._secrets.put(api_key)))
            if replacements:
                await asyncio.to_thread(self._commit_credential_repairs_sync, replacements)
                repaired = len(replacements)
            await asyncio.to_thread(self._record_repair_migration_sync, repaired, None)
        except Exception:
            for _, reference in replacements:
                try:
                    await self._secrets.remove(reference)
                except (KeyError, OSError, RuntimeError):
                    pass
            await asyncio.to_thread(self._record_repair_migration_sync, repaired, "credential_repair_failed")

    async def _import_legacy_values(self, values: Mapping[str, str | None]) -> int:
        imported = 0
        prefixes = (
            ("FLEETOPS_LLM_", "primary", "chat"),
            ("FLEETOPS_SECONDARY_LLM_", "secondary", "chat"),
            ("FLEETOPS_EVAL_SECONDARY_LLM_", "secondary", "chat"),
            ("FLEETOPS_KNOWLEDGE_EMBEDDING_", "embedding", "embedding"),
        )
        found_secondary = False
        for prefix, label, kind in prefixes:
            if prefix == "FLEETOPS_EVAL_SECONDARY_LLM_" and found_secondary:
                continue
            raw = {key[len(prefix):].lower(): value for key, value in values.items() if key.startswith(prefix) and value is not None}
            if not raw.get("model") or not raw.get("base_url"):
                continue
            if prefix == "FLEETOPS_SECONDARY_LLM_":
                found_secondary = True
            api_key = str(raw.get("api_key") or "")
            auth_mode: AuthMode = "api_key" if api_key else "none"
            provider_name = str(raw.get("provider") or "").strip()
            provider_id = _legacy_provider_id(provider_name, raw["base_url"], auth_mode, api_key)
            await self._import_legacy_profile(
                provider_id=provider_id,
                display_name=_legacy_provider_label(provider_name),
                base_url=str(raw["base_url"]),
                auth_mode=auth_mode,
                api_key=api_key or None,
                kind=kind, label=label, request_model_id=str(raw["model"]), raw=raw,
            )
            imported += 1
        return imported

    async def _import_legacy_profile(self, **kwargs: Any) -> None:
        api_key = kwargs.pop("api_key")
        # A duplicate legacy stanza can target an already configured provider.
        # Avoid creating a secret that cannot become reachable from the registry.
        needs_secret = api_key and await asyncio.to_thread(
            self._legacy_provider_needs_secret_sync, str(kwargs["provider_id"])
        )
        secret = await self._secrets.put(api_key) if needs_secret else None
        try:
            await asyncio.to_thread(self._import_legacy_profile_sync, secret, kwargs)
        except Exception:
            if secret is not None:
                await self._secrets.remove(secret)
            raise

    def _ensure_database_sync(self) -> None:
        with self._connection() as connection:
            connection.execute("SELECT 1 FROM model_config_state LIMIT 1")
            row = connection.execute("SELECT 1 FROM model_config_state WHERE singleton=1").fetchone()
            if row is None:
                connection.execute(
                    "INSERT INTO model_config_state(singleton,state,directory_revision,error_summary) VALUES (1,'migrating',0,NULL)"
                )
                for provider_id, display_name in (("openai", "OpenAI"), ("deepseek", "DeepSeek"), ("burncloud", "BurnCloud")):
                    connection.execute(
                        """INSERT OR IGNORE INTO model_providers(provider_id,display_name,protocol,base_url,credential_ref,credential_version,auth_mode,status,origin,revision,last_test_json,created_at,updated_at)
                        VALUES (?,?, 'openai_compatible',NULL,NULL,NULL,'api_key','active','initial',1,NULL,?,?)""",
                        (provider_id, display_name, _now(), _now()),
                    )
            connection.commit()

    def _migration_needed_sync(self) -> bool:
        with self._connection() as connection:
            return connection.execute("SELECT 1 FROM model_config_migrations LIMIT 1").fetchone() is None

    def _migration_recorded_sync(self, version: int) -> bool:
        with self._connection() as connection:
            return connection.execute(
                "SELECT 1 FROM model_config_migrations WHERE migration_version=?",
                (version,),
            ).fetchone() is not None

    def _commit_credential_repairs_sync(
        self, replacements: list[tuple[ProviderRecord, ModelSecretRef]]
    ) -> None:
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                for provider, reference in replacements:
                    cursor = connection.execute(
                        """UPDATE model_providers
                        SET credential_ref=?,credential_version=?,revision=revision+1,updated_at=?
                        WHERE provider_id=? AND credential_ref=? AND credential_version=?""",
                        (
                            reference.ref, reference.version, _now(), provider.provider_id,
                            provider.credential_ref, provider.credential_version,
                        ),
                    )
                    if cursor.rowcount != 1:
                        raise ModelConfigurationError(
                            "configuration_conflict", "Configuration was changed by another request"
                        )
                connection.execute(
                    "UPDATE model_config_state SET directory_revision=directory_revision+1 WHERE singleton=1"
                )
                connection.commit()
            except BaseException:
                connection.rollback()
                raise

    def _record_repair_migration_sync(self, repaired: int, failure: str | None) -> None:
        with self._connection() as connection:
            connection.execute(
                """INSERT OR IGNORE INTO model_config_migrations(
                migration_version,source_summary,result,failure_code,completed_at
                ) VALUES (3,?,?,?,?)""",
                (
                    f"legacy_dpapi_repaired={repaired}",
                    "failed" if failure else "completed",
                    failure,
                    _now(),
                ),
            )
            connection.commit()

    def _finish_migration_sync(self, imported: int, failure: str | None) -> None:
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                state = "error" if failure else "unconfigured"
                connection.execute(
                    "UPDATE model_config_state SET state=?, error_summary=? WHERE singleton=1",
                    (state, failure),
                )
                connection.execute(
                    "INSERT INTO model_config_migrations(migration_version,source_summary,result,failure_code,completed_at) VALUES (1,?,?,?,?)",
                    (f"legacy_env_profiles={imported}", "failed" if failure else "completed", failure, _now()),
                )
                connection.commit()
            except BaseException:
                connection.rollback()
                raise

    def _import_legacy_profile_sync(self, secret: ModelSecretRef | None, kwargs: Mapping[str, Any]) -> None:
        base_url = _normalize_base_url(str(kwargs["base_url"]))
        provider_id = str(kwargs["provider_id"])
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                existing = connection.execute("SELECT provider_id FROM model_providers WHERE provider_id=?", (provider_id,)).fetchone()
                if existing is None:
                    connection.execute(
                        """INSERT INTO model_providers(provider_id,display_name,protocol,base_url,credential_ref,credential_version,auth_mode,status,origin,revision,last_test_json,created_at,updated_at)
                        VALUES (?,?, 'openai_compatible',?,?,?,?, 'active','imported_env',1,NULL,?,?)""",
                        (provider_id, kwargs["display_name"], base_url,
                         secret.ref if secret else None, secret.version if secret else None,
                         kwargs["auth_mode"], _now(), _now()),
                    )
                else:
                    existing_provider = self._provider_from_connection(connection, provider_id)
                    assert existing_provider is not None
                    if existing_provider.base_url is None:
                        connection.execute(
                            """UPDATE model_providers SET display_name=?,base_url=?,credential_ref=?,credential_version=?,auth_mode=?,origin='imported_env',revision=revision+1,updated_at=?
                            WHERE provider_id=?""",
                            (kwargs["display_name"], base_url, secret.ref if secret else None,
                             secret.version if secret else None, kwargs["auth_mode"], _now(), provider_id),
                        )
                profile_id = f"mp-{uuid4().hex}"
                connection.execute(
                    """INSERT INTO model_profiles(profile_id,provider_id,kind,display_name,request_model_id,capabilities_json,enabled,is_default,status,origin,revision,created_at,updated_at)
                    VALUES (?,?,?,?,?,?,?,?, 'active','imported_env',1,?,?)""",
                    (profile_id, provider_id, kwargs["kind"], kwargs["label"], kwargs["request_model_id"],
                     _dump_json(_legacy_capabilities(kwargs["raw"])), 1,
                     1 if kwargs["kind"] == "chat" and not self._has_default_chat(connection) else 0,
                     _now(), _now()),
                )
                if kwargs["kind"] == "chat" and not self._has_default_chat(connection, excluding=profile_id):
                    connection.execute("UPDATE model_config_state SET default_chat_profile_id=? WHERE singleton=1", (profile_id,))
                connection.commit()
            except BaseException:
                connection.rollback()
                raise

    def _legacy_provider_needs_secret_sync(self, provider_id: str) -> bool:
        with self._connection() as connection:
            provider = self._provider_from_connection(connection, provider_id)
            return provider is None or provider.base_url is None

    def _apply_mutation_sync(self, action: str, body: dict[str, object], target: str | None, operation_id: str, secret: ModelSecretRef | None) -> dict[str, object]:
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                expected = _expected_revision(body)
                if action == "create_provider":
                    result = self._create_provider_sync(connection, body, operation_id, secret)
                elif action == "update_provider":
                    result = self._update_provider_sync(connection, str(target), body, expected, operation_id, secret)
                elif action == "archive_provider":
                    result = self._archive_provider_sync(connection, str(target), body, expected, operation_id)
                elif action == "create_profile":
                    result = self._create_profile_sync(connection, str(target), body, expected, operation_id)
                elif action == "create_profiles":
                    result = self._create_profiles_sync(connection, str(target), body, expected, operation_id)
                elif action == "save_configuration":
                    result = self._save_configuration_sync(
                        connection, target, body, expected, operation_id, secret
                    )
                elif action == "update_profile":
                    result = self._update_profile_sync(connection, str(target), body, expected, operation_id)
                elif action == "archive_profile":
                    result = self._archive_profile_sync(connection, str(target), body, expected, operation_id)
                elif action == "select_pending_embedding":
                    result = self._select_pending_embedding_sync(
                        connection, str(target), expected, operation_id
                    )
                elif action == "activate_pending_embedding":
                    result = self._activate_pending_embedding_sync(
                        connection, str(target), expected, operation_id
                    )
                else:
                    raise ModelConfigurationError("invalid_operation", "Model configuration operation is invalid")
                self._set_state_and_revision_sync(connection)
                connection.execute(
                    "INSERT INTO model_config_operations(operation_id,request_hash,stage,result_json,old_credential_ref,new_credential_ref,recovery_status,completed_at) VALUES (?,?,?,?,?,?, 'completed',?)",
                    (operation_id, _request_hash(action, body), "completed", _dump_json(result), None,
                     secret.ref if secret else None, _now()),
                )
                connection.commit()
                return result
            except BaseException:
                connection.rollback()
                raise

    def _create_provider_sync(self, connection, body, operation_id, secret):
        state = connection.execute("SELECT directory_revision FROM model_config_state WHERE singleton=1").fetchone()
        _require_revision(int(state["directory_revision"]), _expected_revision(body))
        provider_id = _identifier(str(body.get("provider_id") or f"provider-{uuid4().hex}"), "provider_id")
        if connection.execute("SELECT 1 FROM model_providers WHERE provider_id=?", (provider_id,)).fetchone():
            raise ModelConfigurationError("provider_id_taken", "Provider ID is already in use")
        auth_mode = _auth_mode(body.get("auth_mode", "api_key"))
        base_url = _normalize_base_url(str(body.get("base_url") or ""))
        if auth_mode == "api_key" and secret is None:
            raise ModelConfigurationError("api_key_required", "An API key is required for this provider")
        display_name = _required_text(body.get("display_name"), "display_name")
        status = "active" if bool(body.get("enabled", True)) else "disabled"
        connection.execute(
            """INSERT INTO model_providers(provider_id,display_name,protocol,base_url,credential_ref,credential_version,auth_mode,status,origin,revision,last_test_json,created_at,updated_at)
            VALUES (?,?, 'openai_compatible',?,?,?,?,?,'user',1,NULL,?,?)""",
            (provider_id, display_name, base_url, secret.ref if secret else None,
             secret.version if secret else None, auth_mode, status, _now(), _now()),
        )
        return {"operation_id": operation_id, "provider_id": provider_id}

    def _update_provider_sync(self, connection, provider_id, body, expected, operation_id, secret):
        provider = self._provider_from_connection(connection, provider_id)
        if provider is None or provider.status == "archived":
            raise ModelConfigurationError("provider_not_found", "Model provider was not found")
        _require_revision(provider.revision, expected)
        auth_mode = _auth_mode(body.get("auth_mode", provider.auth_mode))
        base_url = _normalize_base_url(str(body.get("base_url", provider.base_url or "")))
        if auth_mode == "api_key" and secret is None and provider.credential_ref is None:
            raise ModelConfigurationError("api_key_required", "An API key is required for this provider")
        status = "active" if bool(body.get("enabled", provider.enabled)) else "disabled"
        credential_ref = None if auth_mode == "none" else (secret.ref if secret else provider.credential_ref)
        credential_version = None if auth_mode == "none" else (secret.version if secret else provider.credential_version)
        connection.execute(
            """UPDATE model_providers SET display_name=?,base_url=?,auth_mode=?,credential_ref=?,credential_version=?,status=?,revision=revision+1,updated_at=? WHERE provider_id=?""",
            (_required_text(body.get("display_name", provider.display_name), "display_name"), base_url, auth_mode,
             credential_ref, credential_version,
             status, _now(), provider_id),
        )
        return {"operation_id": operation_id, "provider_id": provider_id}

    def _save_configuration_sync(
        self, connection, provider_id, body, expected, operation_id, secret
    ):
        models = body.get("models", [])
        removed = body.get("removed_models", [])
        if not isinstance(models, list) or not isinstance(removed, list):
            raise ModelConfigurationError("invalid_request", "Model configuration is invalid")

        if provider_id is None:
            provider_result = self._create_provider_sync(connection, body, operation_id, secret)
            provider_id = str(provider_result["provider_id"])
            provider_revision = 1
        else:
            current = self._provider_from_connection(connection, provider_id)
            if current is None or current.status == "archived":
                raise ModelConfigurationError("provider_not_found", "Model provider was not found")
            provider_revision = current.revision + 1
            self._update_provider_sync(
                connection, provider_id, body, expected, operation_id, secret
            )

        retained_ids: set[str] = set()
        created_ids: list[str] = []
        for value in models:
            if not isinstance(value, Mapping):
                raise ModelConfigurationError("invalid_request", "Model configuration is invalid")
            profile_id = value.get("profile_id")
            if profile_id:
                profile_id = str(profile_id)
                profile = self._profile_from_connection(connection, profile_id)
                if profile is None or profile.provider_id != provider_id:
                    raise ModelConfigurationError("profile_not_found", "Model profile was not found")
                if profile_id in retained_ids:
                    raise ModelConfigurationError("invalid_request", "Model profile was submitted twice")
                retained_ids.add(profile_id)
                self._update_profile_sync(
                    connection,
                    profile_id,
                    value,
                    _expected_revision(value),
                    operation_id,
                )
            else:
                result = self._create_profile_sync(
                    connection,
                    provider_id,
                    {**value, "expected_revision": provider_revision},
                    provider_revision,
                    operation_id,
                )
                created_ids.append(str(result["profile_id"]))

        removed_ids: set[str] = set()
        for value in removed:
            if not isinstance(value, Mapping) or not value.get("profile_id"):
                raise ModelConfigurationError("invalid_request", "Removed model is invalid")
            profile_id = str(value["profile_id"])
            profile = self._profile_from_connection(connection, profile_id)
            if profile is None or profile.provider_id != provider_id:
                raise ModelConfigurationError("profile_not_found", "Model profile was not found")
            if profile_id in retained_ids or profile_id in removed_ids:
                raise ModelConfigurationError("invalid_request", "Model profile has conflicting changes")
            removed_ids.add(profile_id)
            self._archive_profile_sync(
                connection,
                profile_id,
                value,
                _expected_revision(value),
                operation_id,
            )

        return {
            "operation_id": operation_id,
            "provider_id": provider_id,
            "created_profile_ids": created_ids,
        }

    def _archive_provider_sync(self, connection, provider_id, body, expected, operation_id):
        provider = self._provider_from_connection(connection, provider_id)
        if provider is None or provider.status == "archived":
            raise ModelConfigurationError("provider_not_found", "Model provider was not found")
        _require_revision(provider.revision, expected)
        active = connection.execute(
            """SELECT 1 FROM runs WHERE status='running' AND model_id IN
            (SELECT profile_id FROM model_profiles WHERE provider_id=?) LIMIT 1""",
            (provider_id,),
        ).fetchone()
        if active:
            raise ModelConfigurationError("model_in_use", "A running session is still using this provider")
        connection.execute("UPDATE model_providers SET status='archived',revision=revision+1,updated_at=? WHERE provider_id=?", (_now(), provider_id))
        connection.execute("UPDATE model_profiles SET status='archived',revision=revision+1,updated_at=? WHERE provider_id=? AND status='active'", (_now(), provider_id))
        return {"operation_id": operation_id, "provider_id": provider_id, "archived": True}

    def _create_profile_sync(self, connection, provider_id, body, expected, operation_id):
        provider = self._provider_from_connection(connection, provider_id)
        if provider is None or provider.status == "archived":
            raise ModelConfigurationError("provider_not_found", "Model provider was not found")
        _require_revision(provider.revision, expected)
        kind = _kind(body.get("kind", "chat"))
        request_model_id = _required_text(body.get("request_model_id"), "request_model_id")
        if connection.execute("SELECT 1 FROM model_profiles WHERE provider_id=? AND request_model_id=? AND kind=? AND status='active'", (provider_id, request_model_id, kind)).fetchone():
            raise ModelConfigurationError("duplicate_request_model_id", "Model request ID already exists for this provider")
        profile_id = _identifier(str(body.get("profile_id") or f"profile-{uuid4().hex}"), "profile_id")
        connection.execute(
            """INSERT INTO model_profiles(profile_id,provider_id,kind,display_name,request_model_id,capabilities_json,enabled,is_default,status,origin,revision,created_at,updated_at)
            VALUES (?,?,?,?,?,?,?,0,'active','user',1,?,?)""",
            (profile_id, provider_id, kind, _required_text(body.get("display_name"), "display_name"), request_model_id,
             _dump_json(_capabilities(body.get("capabilities"))), int(bool(body.get("enabled", True))), _now(), _now()),
        )
        if kind == "chat" and body.get("is_default") is True:
            connection.execute(
                "UPDATE model_config_state SET default_chat_profile_id=? WHERE singleton=1",
                (profile_id,),
            )
        if kind == "embedding" and body.get("is_default") is True:
            connection.execute(
                "UPDATE model_config_state SET pending_embedding_profile_id=? WHERE singleton=1",
                (profile_id,),
            )
        return {"operation_id": operation_id, "profile_id": profile_id, "provider_id": provider_id}

    def _create_profiles_sync(self, connection, provider_id, body, expected, operation_id):
        models = body.get("models")
        if not isinstance(models, list) or not models:
            raise ModelConfigurationError("invalid_request", "Choose one or more models to add")
        provider = self._provider_from_connection(connection, provider_id)
        if provider is None or provider.status == "archived":
            raise ModelConfigurationError("provider_not_found", "Model provider was not found")
        _require_revision(provider.revision, expected)
        created = []
        for value in models:
            if not isinstance(value, Mapping):
                raise ModelConfigurationError("invalid_request", "Model configuration is invalid")
            result = self._create_profile_sync(
                connection,
                provider_id,
                {**value, "expected_revision": expected},
                expected,
                operation_id,
            )
            created.append(result["profile_id"])
        return {
            "operation_id": operation_id,
            "provider_id": provider_id,
            "profile_ids": created,
        }

    def _update_profile_sync(self, connection, profile_id, body, expected, operation_id):
        profile = self._profile_from_connection(connection, profile_id)
        if profile is None or profile.status != "active":
            raise ModelConfigurationError("profile_not_found", "Model profile was not found")
        _require_revision(profile.revision, expected)
        request_model_id = _required_text(body.get("request_model_id", profile.request_model_id), "request_model_id")
        duplicate = connection.execute("SELECT 1 FROM model_profiles WHERE provider_id=? AND request_model_id=? AND kind=? AND status='active' AND profile_id<>?", (profile.provider_id, request_model_id, profile.kind, profile_id)).fetchone()
        if duplicate:
            raise ModelConfigurationError("duplicate_request_model_id", "Model request ID already exists for this provider")
        connection.execute(
            """UPDATE model_profiles SET display_name=?,request_model_id=?,capabilities_json=?,enabled=?,revision=revision+1,updated_at=? WHERE profile_id=?""",
            (_required_text(body.get("display_name", profile.display_name), "display_name"), request_model_id,
             _dump_json(_capabilities(body.get("capabilities", profile.capabilities))), int(bool(body.get("enabled", profile.enabled))), _now(), profile_id),
        )
        if profile.kind == "chat" and body.get("is_default") is True:
            connection.execute(
                "UPDATE model_config_state SET default_chat_profile_id=? WHERE singleton=1",
                (profile_id,),
            )
        if profile.kind == "embedding" and body.get("is_default") is True:
            connection.execute(
                "UPDATE model_config_state SET pending_embedding_profile_id=? WHERE singleton=1",
                (profile_id,),
            )
        return {"operation_id": operation_id, "profile_id": profile_id}

    def _archive_profile_sync(self, connection, profile_id, body, expected, operation_id):
        profile = self._profile_from_connection(connection, profile_id)
        if profile is None or profile.status != "active":
            raise ModelConfigurationError("profile_not_found", "Model profile was not found")
        _require_revision(profile.revision, expected)
        active = connection.execute(
            "SELECT 1 FROM runs WHERE status='running' AND model_id=? LIMIT 1", (profile_id,)
        ).fetchone()
        if active:
            raise ModelConfigurationError("model_in_use", "A running session is still using this model")
        connection.execute("UPDATE model_profiles SET status='archived',enabled=0,revision=revision+1,updated_at=? WHERE profile_id=?", (_now(), profile_id))
        connection.execute(
            """UPDATE model_config_state SET
            active_embedding_profile_id=CASE WHEN active_embedding_profile_id=? THEN NULL ELSE active_embedding_profile_id END,
            pending_embedding_profile_id=CASE WHEN pending_embedding_profile_id=? THEN NULL ELSE pending_embedding_profile_id END
            WHERE singleton=1""",
            (profile_id, profile_id),
        )
        return {"operation_id": operation_id, "profile_id": profile_id, "archived": True}

    def _select_pending_embedding_sync(
        self, connection, profile_id: str, expected: int, operation_id: str
    ) -> dict[str, object]:
        profile = self._profile_from_connection(connection, profile_id)
        if profile is None or profile.status != "active":
            raise ModelConfigurationError("profile_not_found", "Model profile was not found")
        _require_revision(profile.revision, expected)
        provider = self._provider_from_connection(connection, profile.provider_id)
        if (
            profile.kind != "embedding" or not profile.enabled or provider is None
            or provider.status != "active" or not provider.configured
        ):
            raise ModelConfigurationError("embedding_profile_unavailable", "Embedding profile is unavailable")
        connection.execute(
            "UPDATE model_config_state SET pending_embedding_profile_id=? WHERE singleton=1",
            (profile_id,),
        )
        return {"operation_id": operation_id, "pending_embedding_profile_id": profile_id}

    def _activate_pending_embedding_sync(
        self, connection, profile_id: str, expected: int, operation_id: str
    ) -> dict[str, object]:
        profile = self._profile_from_connection(connection, profile_id)
        if profile is None or profile.status != "active":
            raise ModelConfigurationError("profile_not_found", "Model profile was not found")
        _require_revision(profile.revision, expected)
        state = connection.execute(
            "SELECT pending_embedding_profile_id FROM model_config_state WHERE singleton=1"
        ).fetchone()
        if state["pending_embedding_profile_id"] != profile_id:
            raise ModelConfigurationError("embedding_profile_not_pending", "Embedding profile is not pending")
        connection.execute(
            """UPDATE model_config_state
            SET active_embedding_profile_id=?,pending_embedding_profile_id=NULL
            WHERE singleton=1""",
            (profile_id,),
        )
        return {"operation_id": operation_id, "active_embedding_profile_id": profile_id}

    def _set_state_and_revision_sync(self, connection) -> None:
        row = connection.execute("SELECT default_chat_profile_id,directory_revision FROM model_config_state WHERE singleton=1").fetchone()
        default_id = row["default_chat_profile_id"]
        usable = connection.execute(
            """SELECT p.profile_id FROM model_profiles p JOIN model_providers v ON v.provider_id=p.provider_id
            WHERE p.kind='chat' AND p.enabled=1 AND p.status='active' AND v.status='active' AND v.base_url IS NOT NULL
            AND (v.auth_mode='none' OR v.credential_ref IS NOT NULL) ORDER BY p.created_at LIMIT 1"""
        ).fetchone()
        default_usable = connection.execute(
            """SELECT 1 FROM model_profiles p JOIN model_providers v ON v.provider_id=p.provider_id
            WHERE p.profile_id=? AND p.kind='chat' AND p.enabled=1 AND p.status='active' AND v.status='active' AND v.base_url IS NOT NULL
            AND (v.auth_mode='none' OR v.credential_ref IS NOT NULL)""", (default_id,)
        ).fetchone()
        next_default = default_id if default_usable else (str(usable["profile_id"]) if usable else None)
        connection.execute(
            """UPDATE model_profiles SET is_default=CASE WHEN profile_id=? THEN 1 ELSE 0 END
            WHERE kind='chat' AND status='active'""",
            (next_default,),
        )
        connection.execute(
            "UPDATE model_config_state SET state=?,default_chat_profile_id=?,directory_revision=directory_revision+1,error_summary=NULL WHERE singleton=1",
            ("ready" if next_default else "unconfigured", next_default),
        )

    def _read_catalog_sync(self):
        with self._connection() as connection:
            providers = tuple(_provider_row(row) for row in connection.execute("SELECT * FROM model_providers ORDER BY created_at,provider_id"))
            profiles = tuple(_profile_row(row) for row in connection.execute("SELECT * FROM model_profiles ORDER BY created_at,profile_id"))
            row = connection.execute("SELECT * FROM model_config_state WHERE singleton=1").fetchone()
            return providers, profiles, {
                "state": str(row["state"]), "directory_revision": int(row["directory_revision"]),
                "default_chat_profile_id": row["default_chat_profile_id"],
                "active_embedding_profile_id": row["active_embedding_profile_id"],
                "pending_embedding_profile_id": row["pending_embedding_profile_id"],
            }

    def _provider_sync(self, provider_id: str) -> ProviderRecord | None:
        with self._connection() as connection:
            return self._provider_from_connection(connection, provider_id)

    @staticmethod
    def _provider_from_connection(connection, provider_id: str) -> ProviderRecord | None:
        row = connection.execute("SELECT * FROM model_providers WHERE provider_id=?", (provider_id,)).fetchone()
        return _provider_row(row) if row is not None else None

    @staticmethod
    def _profile_from_connection(connection, profile_id: str) -> ProfileRecord | None:
        row = connection.execute("SELECT * FROM model_profiles WHERE profile_id=?", (profile_id,)).fetchone()
        return _profile_row(row) if row is not None else None

    @staticmethod
    def _has_default_chat(connection, excluding: str | None = None) -> bool:
        query = "SELECT 1 FROM model_profiles WHERE kind='chat' AND status='active'"
        values: tuple[object, ...] = ()
        if excluding:
            query += " AND profile_id<>?"
            values = (excluding,)
        return connection.execute(query, values).fetchone() is not None

    def _operation_sync(self, operation_id: str) -> dict[str, object] | None:
        with self._connection() as connection:
            row = connection.execute("SELECT result_json FROM model_config_operations WHERE operation_id=? AND stage='completed'", (operation_id,)).fetchone()
            return json.loads(str(row["result_json"])) if row else None

    def _save_test_result_sync(self, provider_id: str, result: Mapping[str, object]) -> None:
        with self._connection() as connection:
            connection.execute("UPDATE model_providers SET last_test_json=?,updated_at=? WHERE provider_id=?", (_dump_json(result), _now(), provider_id))
            connection.commit()

    def _record_run_snapshot_sync(self, run_id: str, profile_id: str) -> None:
        with self._connection() as connection:
            profile = self._profile_from_connection(connection, profile_id)
            if profile is None:
                raise ModelConfigurationError("profile_not_found", "Model profile was not found")
            provider = self._provider_from_connection(connection, profile.provider_id)
            if provider is None:
                raise ModelConfigurationError("provider_not_found", "Model provider was not found")
            connection.execute(
                """INSERT OR REPLACE INTO run_model_snapshots(
                    run_id,profile_id,provider_revision,profile_revision,display_name,
                    request_model_id,protocol,endpoint_summary,capabilities_json
                ) VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    run_id, profile.profile_id, provider.revision, profile.revision,
                    profile.display_name, profile.request_model_id, provider.protocol,
                    _endpoint_summary(provider.base_url), _dump_json(profile.capabilities),
                ),
            )
            connection.commit()

    async def _probe_connection(self, provider: ProviderRecord, body: Mapping[str, object]) -> tuple[str, str | None]:
        base_url = _normalize_base_url(str(body.get("base_url", provider.base_url or "")))
        await _validate_probe_target(base_url)
        api_key: str | None = None
        auth_mode = _auth_mode(body.get("auth_mode", provider.auth_mode))
        if auth_mode == "api_key":
            if _has_new_api_key(body):
                api_key = str(body["api_key"])
            elif provider.credential_ref and provider.credential_version:
                try:
                    api_key = await self._secrets.resolve(
                        ModelSecretRef(provider.credential_ref, provider.credential_version)
                    )
                except (KeyError, OSError, RuntimeError) as exc:
                    raise ModelConfigurationError(
                        "credential_unavailable",
                        "The stored API key cannot be read; replace it in provider settings",
                    ) from exc
            else:
                raise ModelConfigurationError("api_key_required", "An API key is required for this provider")
        return base_url, api_key

    @contextmanager
    def _connection(self):
        connection = sqlite3.connect(self._path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        try:
            yield connection
        finally:
            connection.close()


def _client_for(provider: ProviderRecord, profile: ProfileRecord, api_key: str) -> LLMClient:
    settings = LLMSettings(
        model=profile.request_model_id, api_key=api_key or "local-no-auth", base_url=provider.base_url,
        tool_calling=bool(profile.capabilities["tool_calling"]),
        provider_structured_output=bool(profile.capabilities["provider_structured_output"]),
        timeout_seconds=float(profile.capabilities["timeout_seconds"]),
        context_window_tokens=int(profile.capabilities["context_window_tokens"]),
        max_output_tokens=profile.capabilities["max_output_tokens"],
        attachments=bool(profile.capabilities["attachments"]), input_text=bool(profile.capabilities["input_text"]),
        input_image=bool(profile.capabilities["input_image"]), input_pdf=bool(profile.capabilities["input_pdf"]),
        input_audio=bool(profile.capabilities["input_audio"]), provider_file_api=bool(profile.capabilities["provider_file_api"]),
        accepted_mime_types=tuple(profile.capabilities["accepted_mime_types"]),
        attachment_transports=tuple(profile.capabilities["attachment_transports"]),
    )
    return build_llm_client(settings, profile_id=profile.profile_id)


def _draft_provider(body: Mapping[str, object]) -> ProviderRecord:
    return ProviderRecord(
        provider_id="draft",
        display_name=str(body.get("display_name") or "Draft provider"),
        protocol="openai_compatible",
        base_url=None,
        auth_mode=_auth_mode(body.get("auth_mode", "api_key")),
        credential_ref=None,
        credential_version=None,
        status="active",
        origin="draft",
        revision=0,
        last_test=None,
    )


def _provider_row(row: sqlite3.Row) -> ProviderRecord:
    return ProviderRecord(
        provider_id=str(row["provider_id"]), display_name=str(row["display_name"]), protocol=str(row["protocol"]),
        base_url=str(row["base_url"]) if row["base_url"] else None, auth_mode=_auth_mode(row["auth_mode"]),
        credential_ref=str(row["credential_ref"]) if row["credential_ref"] else None,
        credential_version=int(row["credential_version"]) if row["credential_version"] else None,
        status=str(row["status"]), origin=str(row["origin"]), revision=int(row["revision"]),
        last_test=json.loads(str(row["last_test_json"])) if row["last_test_json"] else None,
    )


def _profile_row(row: sqlite3.Row) -> ProfileRecord:
    return ProfileRecord(
        profile_id=str(row["profile_id"]), provider_id=str(row["provider_id"]), kind=_kind(row["kind"]),
        display_name=str(row["display_name"]), request_model_id=str(row["request_model_id"]),
        capabilities=json.loads(str(row["capabilities_json"])), enabled=bool(row["enabled"]),
        is_default=bool(row["is_default"]), status=str(row["status"]), origin=str(row["origin"]), revision=int(row["revision"]),
    )


def _capabilities(value: object) -> dict[str, object]:
    raw = value if isinstance(value, Mapping) else {}
    result: dict[str, object] = {
        "timeout_seconds": _bounded_float(raw.get("timeout_seconds", 60), "timeout_seconds", 1, 300),
        "tool_calling": bool(raw.get("tool_calling", True)),
        "provider_structured_output": bool(raw.get("provider_structured_output", False)),
        "context_window_tokens": _bounded_int(raw.get("context_window_tokens", 256_000), "context_window_tokens", 1_024, 10_000_000),
        "max_output_tokens": raw.get("max_output_tokens"), "attachments": bool(raw.get("attachments", False)),
        "input_text": bool(raw.get("input_text", True)), "input_image": bool(raw.get("input_image", False)),
        "input_pdf": bool(raw.get("input_pdf", False)), "input_audio": bool(raw.get("input_audio", False)),
        "provider_file_api": bool(raw.get("provider_file_api", False)),
        "embedding_dimension": _bounded_int(raw.get("embedding_dimension", 1536), "embedding_dimension", 1, 100_000),
        "accepted_mime_types": list(raw.get("accepted_mime_types") or []),
        "attachment_transports": list(raw.get("attachment_transports") or []),
    }
    if result["max_output_tokens"] is not None:
        result["max_output_tokens"] = _bounded_int(result["max_output_tokens"], "max_output_tokens", 1, 10_000_000)
    if not all(isinstance(item, str) and "/" in item for item in result["accepted_mime_types"]):
        raise ModelConfigurationError("invalid_capabilities", "accepted_mime_types is invalid")
    allowed = {"media_part", "provider_file", "text_extract"}
    if not set(result["attachment_transports"]).issubset(allowed):
        raise ModelConfigurationError("invalid_capabilities", "attachment_transports is invalid")
    return result


def _legacy_capabilities(raw: Mapping[str, Any]) -> dict[str, object]:
    def yes(name: str, default: bool = False) -> bool:
        return str(raw.get(name, str(default))).strip().lower() in {"1", "true", "yes", "on"}
    return _capabilities({
        "timeout_seconds": raw.get("timeout_seconds", 60), "tool_calling": yes("tool_calling"),
        "provider_structured_output": yes("provider_structured_output"),
        "context_window_tokens": raw.get("context_window_tokens", 256_000),
        "max_output_tokens": raw.get("max_output_tokens") or None, "attachments": yes("attachments"),
        "input_text": yes("input_text", True), "input_image": yes("input_image"), "input_pdf": yes("input_pdf"),
        "input_audio": yes("input_audio"), "provider_file_api": yes("provider_file_api"),
        "accepted_mime_types": _split_values(raw.get("accepted_mime_types")),
        "attachment_transports": _split_values(raw.get("attachment_transports")),
    })


def _normalize_base_url(value: str) -> str:
    parsed = urlsplit(value.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ModelConfigurationError("invalid_base_url", "Base URL must be an HTTP(S) origin without credentials, query, or fragment")
    return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path.rstrip("/"), "", ""))


async def _validate_probe_target(base_url: str) -> None:
    """Prevent provider checks from probing non-loopback private networks."""

    parsed = urlsplit(base_url)
    host = parsed.hostname
    if host is None:
        raise ModelConfigurationError("invalid_base_url", "Base URL host is required")
    if host.lower() == "localhost":
        return
    try:
        addresses = {
            item[4][0]
            for item in await asyncio.get_running_loop().getaddrinfo(
                host, parsed.port or (443 if parsed.scheme == "https" else 80), type=0
            )
        }
    except OSError as exc:
        raise ModelConfigurationError("invalid_probe_target", "Model provider host could not be resolved") from exc
    for address in addresses:
        value = ipaddress.ip_address(address)
        if not value.is_loopback and (
            value.is_private or value.is_link_local or value.is_reserved or value.is_unspecified
        ):
            raise ModelConfigurationError(
                "invalid_probe_target", "Connection tests may only target public hosts or loopback"
            )


def _endpoint_summary(base_url: str | None) -> str | None:
    if base_url is None:
        return None
    parsed = urlsplit(base_url)
    return urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))


def _auth_header(api_key: str | None) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"} if api_key else {}


def _legacy_provider_label(value: str) -> str:
    normalized = value.strip().lower()
    return {"openai": "OpenAI", "deepseek": "DeepSeek", "burncloud": "BurnCloud"}.get(normalized, value.strip() or "Imported OpenAI Compatible")


def _legacy_provider_id(value: str, base_url: str, auth_mode: AuthMode, api_key: str) -> str:
    normalized = value.strip().lower()
    if normalized in {"openai", "deepseek", "burncloud"}:
        return normalized
    fingerprint = hashlib.sha256(f"{_normalize_base_url(base_url)}:{auth_mode}:{api_key}".encode()).hexdigest()[:16]
    return f"imported-{fingerprint}"


def _legacy_provider_keys(values: Mapping[str, str | None]) -> dict[str, str]:
    result: dict[str, str] = {}
    prefixes = (
        "FLEETOPS_LLM_",
        "FLEETOPS_SECONDARY_LLM_",
        "FLEETOPS_EVAL_SECONDARY_LLM_",
        "FLEETOPS_KNOWLEDGE_EMBEDDING_",
    )
    for prefix in prefixes:
        raw = {
            key[len(prefix):].lower(): value
            for key, value in values.items()
            if key.startswith(prefix) and value is not None
        }
        api_key = str(raw.get("api_key") or "").strip()
        base_url = str(raw.get("base_url") or "").strip()
        if not api_key or not base_url:
            continue
        provider_name = str(raw.get("provider") or "").strip()
        provider_id = _legacy_provider_id(provider_name, base_url, "api_key", api_key)
        result.setdefault(provider_id, api_key)
        result.setdefault(f"base_url:{_normalize_base_url(base_url)}", api_key)
    return result


def _identifier(value: str, field: str) -> str:
    if not value or len(value) > 128 or not all(char.islower() or char.isdigit() or char in "-_" for char in value):
        raise ModelConfigurationError("invalid_identifier", f"{field} must contain lowercase letters, numbers, hyphens, or underscores")
    return value


def _required_text(value: object, field: str) -> str:
    text = str(value or "").strip()
    if not text or len(text) > 512:
        raise ModelConfigurationError("invalid_request", f"{field} is required")
    return text


def _auth_mode(value: object) -> AuthMode:
    if value not in {"api_key", "none"}:
        raise ModelConfigurationError("invalid_auth_mode", "auth_mode must be api_key or none")
    return value  # type: ignore[return-value]


def _kind(value: object) -> ModelKind:
    if value not in {"chat", "embedding"}:
        raise ModelConfigurationError("invalid_model_kind", "kind must be chat or embedding")
    return value  # type: ignore[return-value]


def _expected_revision(body: Mapping[str, object]) -> int:
    try:
        value = int(body["expected_revision"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ModelConfigurationError("invalid_request", "expected_revision is required") from exc
    if value < 0:
        raise ModelConfigurationError("invalid_request", "expected_revision is invalid")
    return value


def _require_revision(actual: int, expected: int) -> None:
    if actual != expected:
        raise ModelConfigurationError("settings_conflict", "Configuration was changed in another Settings view")


def _operation_id(body: Mapping[str, object]) -> str:
    value = str(body.get("operation_id") or f"operation-{uuid4().hex}")
    return _identifier(value, "operation_id")


def _has_new_api_key(body: Mapping[str, object]) -> bool:
    return isinstance(body.get("api_key"), str) and bool(str(body["api_key"]).strip())


def _request_hash(action: str, body: Mapping[str, object]) -> str:
    safe = {key: value for key, value in body.items() if key != "api_key"}
    return hashlib.sha256(f"{action}:{_dump_json(safe)}".encode()).hexdigest()


def _bounded_int(value: object, field: str, minimum: int, maximum: int) -> int:
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise ModelConfigurationError("invalid_capabilities", f"{field} is invalid") from exc
    if not minimum <= result <= maximum:
        raise ModelConfigurationError("invalid_capabilities", f"{field} is out of range")
    return result


def _bounded_float(value: object, field: str, minimum: float, maximum: float) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ModelConfigurationError("invalid_capabilities", f"{field} is invalid") from exc
    if not minimum <= result <= maximum:
        raise ModelConfigurationError("invalid_capabilities", f"{field} is out of range")
    return result


def _split_values(value: object) -> list[str]:
    return [part.strip() for part in str(value or "").split(",") if part.strip()]


def _dump_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
