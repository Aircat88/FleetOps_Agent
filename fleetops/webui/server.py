"""Production assembly and local-only Uvicorn runner."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fleetops.bootstrap.application import build_fleetops_application
from fleetops.config.application import FleetOpsSettings
from fleetops.model_configuration.bootstrap import initialize_model_configuration
from fleetops.webui.app import create_webui_app
from fleetops.webui.event_hub import SessionEventHub


def build_production_webui(*, environment_id: str, static_dir: Path | None = None):
    """Build from the persistent registry; `.env` is only a first-run importer."""

    settings = FleetOpsSettings(_env_file=None)
    model_runtime = asyncio.run(initialize_model_configuration(settings))
    registry = model_runtime.registry
    configuration = model_runtime.service
    default_id = registry.default_profile_id
    default_client = registry[default_id] if default_id is not None else registry.unconfigured_client()
    event_hub = SessionEventHub()
    application = build_fleetops_application(
        default_client,
        model_profiles=registry.profiles,
        model_runtime_registry=registry,
        model_configuration=configuration,
        application_settings=settings,
        environment_id=environment_id,
        product_event_sink=event_hub,
    )

    def publish(snapshot) -> None:
        object.__setattr__(application, "model_profiles", snapshot.profiles)

    configuration.set_publish_listener(publish)
    if application.redactor is not None:
        configuration.set_redaction_listener(application.redactor.replace_secrets)
    asyncio.run(configuration.refresh_runtime())
    return create_webui_app(
        application,
        event_hub=event_hub,
        static_dir=static_dir,
    )


def run_webui(*, environment_id: str, port: int = 8765) -> None:
    import uvicorn

    app = build_production_webui(environment_id=environment_id)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")
