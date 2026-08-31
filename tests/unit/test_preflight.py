from __future__ import annotations

from pathlib import Path

from fleetops.bootstrap.preflight import run_preflight


def test_preflight_allows_webui_start_without_legacy_llm_environment(
    monkeypatch, tmp_path
) -> None:
    repository = Path(__file__).resolve().parents[2]
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FLEETOPS_APP_POLICY_PATH", str(repository / "config/policies/demo.yaml"))
    monkeypatch.setenv("FLEETOPS_APP_AGENT_CONFIG_PATH", str(repository / "config/agents/fleetops.yaml"))
    monkeypatch.setenv("FLEETOPS_APP_PLUGIN_CONFIG_PATH", str(repository / "config/plugins/fleetops.yaml"))
    monkeypatch.setenv("FLEETOPS_APP_DENY_PATTERNS_PATH", str(repository / "config/policies/deny_patterns.yaml"))
    monkeypatch.setenv("FLEETOPS_APP_WORKSPACE_ROOT", str(workspace))
    monkeypatch.setenv("FLEETOPS_APP_APP_DATA_ROOT", str(tmp_path / "fleetops-data"))
    for key in (
        "FLEETOPS_LLM_API_KEY",
        "FLEETOPS_LLM_BASE_URL",
        "FLEETOPS_LLM_MODEL",
        "FLEETOPS_LLM_TOOL_CALLING",
    ):
        monkeypatch.delenv(key, raising=False)

    report = run_preflight("demo")

    assert report.ok
    assert all(check.name != "llm.configuration" for check in report.checks)
