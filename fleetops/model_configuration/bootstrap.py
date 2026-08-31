"""One authoritative bootstrap path for the persistent model registry."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from fleetops.config.application import FleetOpsSettings
from fleetops.infrastructure.credentials.model_secret_store import ModelSecretStore
from fleetops.infrastructure.session.sqlite import SQLiteSessionStore
from fleetops.model_configuration.service import (
    ModelConfigurationService,
    ModelRuntimeRegistry,
)


@dataclass(frozen=True, slots=True)
class ModelConfigurationRuntime:
    """Initialized model configuration services for one application process."""

    service: ModelConfigurationService
    registry: ModelRuntimeRegistry


async def initialize_model_configuration(
    settings: FleetOpsSettings,
    *,
    legacy_env_path: Path | None = None,
) -> ModelConfigurationRuntime:
    """Create the registry and perform the one-time legacy import if needed."""

    await SQLiteSessionStore(settings.session_db_path).initialize()
    registry = ModelRuntimeRegistry()
    service = ModelConfigurationService(
        settings.session_db_path,
        ModelSecretStore(settings.secure_credential_root),
        registry,
    )
    await service.initialize(
        legacy_env_path=legacy_env_path or Path.cwd() / ".env",
    )
    return ModelConfigurationRuntime(service=service, registry=registry)
