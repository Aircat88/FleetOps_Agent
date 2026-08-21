"""Production assembly and local-only Uvicorn runner."""

from __future__ import annotations

from pathlib import Path

from fleetops.bootstrap.application import build_fleetops_application
from fleetops.bootstrap.runtime import build_llm_client
from fleetops.config.llm import load_webui_llm_profiles
from fleetops.security.redaction import SecretRedactor
from fleetops.webui.app import create_webui_app
from fleetops.webui.event_hub import SessionEventHub


def build_production_webui(*, environment_id: str, static_dir: Path | None = None):
    configured = load_webui_llm_profiles()
    profiles = tuple(profile for profile, _ in configured)
    clients = {profile.profile_id: build_llm_client(settings) for profile, settings in configured}
    default_profile = next(item for item in profiles if item.is_default)
    event_hub = SessionEventHub()
    application = build_fleetops_application(
        clients[default_profile.profile_id],
        llm_clients=clients,
        model_profiles=profiles,
        environment_id=environment_id,
        redaction_secrets=tuple(settings.api_key.get_secret_value() for _, settings in configured),
        product_event_sink=event_hub,
    )
    return create_webui_app(
        application,
        event_hub=event_hub,
        static_dir=static_dir,
    )


def run_webui(*, environment_id: str, port: int = 8765) -> None:
    import uvicorn

    app = build_production_webui(environment_id=environment_id)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")
