"""Fast, structured checks performed before product assembly."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile, TemporaryDirectory

from pydantic import ValidationError

from fleetops.config.agent_tools import load_agent_tool_config
from fleetops.config.application import FleetOpsSettings
from fleetops.config.llm import LLMSettings
from fleetops.config.policy import load_deny_patterns, load_policy_config
from fleetops.config.plugins import load_plugin_settings
from fleetops.infrastructure.inventory.yaml_repository import YamlInventoryRepository


@dataclass(frozen=True, slots=True)
class PreflightCheck:
    name: str
    status: str
    summary: str
    fix: str | None = None


@dataclass(frozen=True, slots=True)
class PreflightReport:
    environment_id: str
    checks: tuple[PreflightCheck, ...]
    model: str | None = None
    workspace_root: str | None = None

    @property
    def ok(self) -> bool:
        return all(item.status != "error" for item in self.checks)


def run_preflight(environment_id: str) -> PreflightReport:
    checks: list[PreflightCheck] = []
    llm: LLMSettings | None = None
    app: FleetOpsSettings | None = None
    try:
        llm = LLMSettings()
        checks.append(
            PreflightCheck(
                "llm.configuration",
                "ok",
                f"adapter={llm.adapter}, model={llm.model}, base_url=configured, api_key=configured",
            )
        )
        if not llm.tool_calling:
            checks.append(
                PreflightCheck(
                    "llm.tool_calling",
                    "error",
                    "configured model does not declare tool calling",
                    "Set FLEETOPS_LLM_TOOL_CALLING=true after verifying provider support.",
                )
            )
    except ValidationError as exc:
        missing = sorted({str(error["loc"][0]) for error in exc.errors()})
        keys = ", ".join(f"FLEETOPS_LLM_{name.upper()}" for name in missing)
        checks.append(
            PreflightCheck(
                "llm.configuration",
                "error",
                f"missing or invalid settings: {keys}",
                "Set the listed keys in .env; use .env.example as the template.",
            )
        )

    try:
        app = FleetOpsSettings()
        inventory = YamlInventoryRepository(app.inventory_path).load()
        policy = load_policy_config(app.policy_path)
        load_agent_tool_config(app.agent_config_path)
        load_plugin_settings(app.plugin_config_path)
        load_deny_patterns(app.deny_patterns_path)
        if inventory.environment.id != environment_id:
            raise ValueError(
                f"Inventory environment is {inventory.environment.id}, expected {environment_id}"
            )
        if policy.environment_id != environment_id:
            raise ValueError(
                f"Policy environment is {policy.environment_id}, expected {environment_id}"
            )
        checks.append(
            PreflightCheck(
                "product.configuration",
                "ok",
                f"inventory/policy/tools agree on environment={environment_id}",
            )
        )
    except Exception as exc:
        checks.append(
            PreflightCheck(
                "product.configuration",
                "error",
                f"{type(exc).__name__}: {exc}",
                "Correct FLEETOPS_APP_* paths or environment IDs, then rerun doctor.",
            )
        )

    if app is not None:
        _check_workspace(app.workspace_root, checks)
        _check_data_paths(app, checks)
    checks.append(
        PreflightCheck(
            "ssh.host_identity",
            "warning",
            "unverified; SSH server host keys are not authenticated in Phase 5.5.1",
            "Do not use remote production targets until Phase 5.5.2 host-key verification is enabled.",
        )
    )
    return PreflightReport(
        environment_id,
        tuple(checks),
        model=llm.model if llm is not None else None,
        workspace_root=str(app.workspace_root.resolve()) if app is not None else None,
    )


def _check_workspace(path: Path, checks: list[PreflightCheck]) -> None:
    resolved = path.resolve()
    if not resolved.is_dir():
        checks.append(
            PreflightCheck(
                "workspace",
                "error",
                f"directory does not exist: {resolved}",
                "Create it or set FLEETOPS_APP_WORKSPACE_ROOT to an existing directory.",
            )
        )
        return
    try:
        with TemporaryDirectory(prefix=".fleetops-preflight-", dir=resolved):
            pass
        checks.append(PreflightCheck("workspace", "ok", f"read/write: {resolved}"))
    except OSError as exc:
        checks.append(
            PreflightCheck(
                "workspace",
                "error",
                f"write probe failed: {type(exc).__name__}",
                "Grant read/write access or select another workspace.",
            )
        )


def _check_data_paths(app: FleetOpsSettings, checks: list[PreflightCheck]) -> None:
    paths = (
        app.session_db_path,
        app.artifact_root / ".probe",
        app.audit_path,
        app.trace_path,
        app.app_data_root / "plugins" / ".probe",
    )
    try:
        for path in paths:
            path.resolve().parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=path.resolve().parent, prefix="preflight-", delete=True):
                pass
        with TemporaryDirectory(
            prefix="sqlite-preflight-", dir=app.session_db_path.resolve().parent
        ) as sqlite_probe:
            connection = sqlite3.connect(str(Path(sqlite_probe) / "probe.sqlite3"))
            try:
                connection.execute("PRAGMA quick_check").fetchone()
            finally:
                connection.close()
        checks.append(
            PreflightCheck(
                "app_data", "ok", f"paths writable under {app.app_data_root.resolve()}"
            )
        )
    except OSError as exc:
        checks.append(
            PreflightCheck(
                "app_data",
                "error",
                f"path initialization failed: {type(exc).__name__}",
                "Correct FLEETOPS_APP_* data paths and directory permissions.",
            )
        )
