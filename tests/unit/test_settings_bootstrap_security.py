from __future__ import annotations

import json
from dataclasses import replace

import pytest
from pydantic import SecretStr, ValidationError

from fleetops.agent_runtime.budgets import BudgetLimits
from fleetops.agent_runtime.run_context import RunSpec
from fleetops.bootstrap.runtime import (
    BootstrapConfigurationError,
    build_llm_client,
    build_runtime,
    new_run_context,
)
from fleetops.bootstrap.application import FleetOpsApplication, build_fleetops_application
from fleetops.config.application import FleetOpsSettings
from fleetops.config.context import ContextSettings
from fleetops.config.llm import LLMSettings
from fleetops.config.runtime import RuntimeSettings
from fleetops.security.redaction import SecretRedactor
from fleetops.testing.fake_event_sink import MemoryEventSink
from fleetops.testing.fake_llm import FakeLLM
from fleetops.llm.types import DEFAULT_CONTEXT_WINDOW_TOKENS, ModelCapabilities
from fleetops.testing.fake_ports import (
    FakeRedactor,
    MemoryAuditPort,
    MemoryArtifactStore,
    StaticPolicy,
    StaticTargetResolver,
)
from fleetops.tools.builtin.fleetops_request_user_input import RequestUserInputTool
from fleetops.tools.core.registry import ToolRegistry
from fleetops.tools.core.types import ToolCallIntent, ToolStatus
from tests.conftest import make_context, make_spec


def registry():
    value = ToolRegistry()
    value.register(RequestUserInputTool())
    return value.freeze()


def bundle():
    return build_runtime(
        FakeLLM([], model_id="fake-model"),
        RuntimeSettings(),
        registry(),
        StaticPolicy(),
        StaticTargetResolver({"app-01"}),
        MemoryAuditPort(),
        MemoryArtifactStore(),
        FakeRedactor(),
        environment_id="demo",
    )


def spec(tool_snapshot=None, **overrides):
    values = dict(
        agent_id="agent",
        agent_version="v1",
        workflow_id="workflow",
        workflow_version="v1",
        environment_id="demo",
        model_id="fake-model",
        tool_snapshot=(
            registry().snapshot().contracts
            if tool_snapshot is None else tool_snapshot
        ),
        prompt_version="p1",
        policy_version="test-policy-v1",
    )
    values.update(overrides)
    return RunSpec(**values)


def test_llm_settings_accept_configured_model_and_hide_secret(monkeypatch):
    monkeypatch.delenv("FLEETOPS_LLM_CONTEXT_WINDOW_TOKENS", raising=False)
    settings = LLMSettings(
        api_key=SecretStr("super-secret"),
        base_url="https://api.example.test/v1",
        model="provider-model-a",
        tool_calling=False,
        _env_file=None,
    )
    assert settings.model == "provider-model-a"
    assert settings.context_window_tokens == DEFAULT_CONTEXT_WINDOW_TOKENS
    assert "super-secret" not in repr(settings)
    assert "super-secret" not in str(settings.model_dump())
    with pytest.raises(ValidationError):
        LLMSettings(api_key="x", base_url="https://example.test", tool_calling=False, model="   ")


def test_settings_load_llm_and_runtime_values_from_dotenv(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        "FLEETOPS_LLM_MODEL=provider-model-b\n"
        "FLEETOPS_LLM_API_KEY=dotenv-secret\n"
        "FLEETOPS_LLM_BASE_URL=https://api.example.test/v1\n"
        "FLEETOPS_LLM_TOOL_CALLING=false\n"
        "FLEETOPS_LLM_CONTEXT_WINDOW_TOKENS=192000\n"
        "FLEETOPS_CONTEXT_COMPACTION_TRIGGER_PERCENT=75\n"
        "FLEETOPS_RUNTIME_MAX_STEPS=7\n",
        encoding="utf-8",
    )
    assert LLMSettings().model == "provider-model-b"
    assert RuntimeSettings().max_steps == 7
    assert LLMSettings().context_window_tokens == 192_000
    assert ContextSettings().compaction_trigger_percent == 75


def test_build_llm_client_uses_configured_model():
    client = build_llm_client(
        LLMSettings(
            model="gpt-compatible-model",
            api_key="test-key",
            base_url="https://api.example.test/v1",
            tool_calling=False,
        )
    )
    assert client.model_id == "gpt-compatible-model"
    assert client._client.max_retries == 0
    assert client.capabilities.context_window_tokens == DEFAULT_CONTEXT_WINDOW_TOKENS


@pytest.mark.parametrize("kwargs", [{"max_steps": 0}, {"max_tokens": 0}, {"max_concurrent_tools": 0}])
def test_runtime_settings_reject_invalid_limits(kwargs):
    with pytest.raises(ValidationError):
        RuntimeSettings(**kwargs)


def test_phase3_default_reasoning_budgets_are_64():
    settings = RuntimeSettings(_env_file=None)
    limits = BudgetLimits()

    assert (settings.max_steps, settings.max_llm_calls) == (64, 64)
    assert (limits.max_steps, limits.max_llm_calls) == (64, 64)


def test_runtime_uses_frozen_registry_and_context_snapshots():
    built = bundle()
    assert built.toolset.names == ("fleetops_request_user_input",)
    first = new_run_context(built, "actor", spec(), MemoryEventSink(), run_id="a")
    second = new_run_context(built, "actor", spec(), MemoryEventSink(), run_id="b")
    assert first.budget is not second.budget
    with pytest.raises(BootstrapConfigurationError):
        new_run_context(built, "actor", spec(model_id="other"), MemoryEventSink())
    with pytest.raises(BootstrapConfigurationError):
        new_run_context(built, "actor", spec(tool_snapshot=()), MemoryEventSink())


def test_run_spec_derives_tool_names_from_the_complete_frozen_contract():
    built = bundle()
    tool = built.toolset.contracts[0]
    run_spec = spec(tool_snapshot=(tool,))

    assert run_spec.tool_names == ("fleetops_request_user_input",)
    altered = replace(tool, binding_hash="different-implementation")
    with pytest.raises(BootstrapConfigurationError, match="Tool contract"):
        new_run_context(
            built,
            "actor",
            spec(tool_snapshot=(altered,)),
            MemoryEventSink(),
        )


@pytest.mark.asyncio
async def test_application_defaults_missing_tool_model_context_window(tmp_path):
    settings = FleetOpsSettings(
        workspace_root=tmp_path / "workspace",
        app_data_root=tmp_path / "data",
        session_db_path=tmp_path / "sessions.sqlite3",
        artifact_root=tmp_path / "artifacts",
        credential_store_path=tmp_path / "credentials.json",
        audit_path=tmp_path / "audit.jsonl",
        trace_path=tmp_path / "trace.jsonl",
        trace_enabled=False,
        _env_file=None,
    )
    application = build_fleetops_application(
        FakeLLM(
            (),
            capabilities=ModelCapabilities(True, False, True, None),
        ),
        application_settings=settings,
    )
    try:
        assert (
            application.runtime.model_capabilities.context_window_tokens
            == DEFAULT_CONTEXT_WINDOW_TOKENS
        )
    finally:
        await application.close()


def test_secret_redactor_handles_api_key_and_private_key():
    redactor = SecretRedactor(("fixed-secret",))
    text = """fixed-secret Bearer abc.def api_key=hello
-----BEGIN PRIVATE KEY-----
private-material
-----END PRIVATE KEY-----"""
    result = redactor.redact(text)
    assert "fixed-secret" not in result
    assert "abc.def" not in result
    assert "private-material" not in result


@pytest.mark.asyncio
async def test_application_builds_and_closes_with_local_executor(tmp_path):
    settings = FleetOpsSettings(
        workspace_root=tmp_path / "workspace",
        artifact_root=tmp_path / "artifacts",
        session_db_path=tmp_path / "sessions.sqlite3",
        credential_store_path=tmp_path / "credentials.json",
        audit_path=tmp_path / "audit" / "audit.jsonl",
        trace_path=tmp_path / "trace" / "runtime.jsonl",
        trace_enabled=False,
        _env_file=None,
    )

    application = build_fleetops_application(
        FakeLLM([], model_id="fake-model"),
        application_settings=settings,
    )
    await application.close()

    assert application.default_workspace_root == (tmp_path / "workspace").resolve()
    assert application.default_workspace_root.is_dir()


@pytest.mark.asyncio
@pytest.mark.parametrize(("failures", "raises"), ((2, False), (4, True)))
async def test_application_close_retries_and_surfaces_local_audit_health(
    failures, raises
):
    class Sessions:
        async def stop_accepting(self):
            return None

        async def cancel_active_runs(self):
            return None

    class Expiry:
        async def close(self):
            return None

    class Remote:
        def __init__(self):
            self.closed = False

        async def close(self):
            self.closed = True

    class Web:
        async def close(self):
            return None

    class LocalExecution:
        def __init__(self):
            self.remaining = failures
            self.retries = 0

        async def cleanup_all(self):
            return None

        async def health_issues(self):
            return (object(),) if self.remaining else ()

        async def retry_audit_finalizations(self):
            self.retries += 1
            self.remaining -= 1
            return (object(),) if self.remaining else ()

    remote = Remote()
    local_execution = LocalExecution()
    application = FleetOpsApplication(
        profile=None,  # type: ignore[arg-type]
        runtime=None,  # type: ignore[arg-type]
        agent=None,  # type: ignore[arg-type]
        sessions=Sessions(),  # type: ignore[arg-type]
        inventory=None,  # type: ignore[arg-type]
        remote=remote,  # type: ignore[arg-type]
        artifacts=None,  # type: ignore[arg-type]
        session_store=None,  # type: ignore[arg-type]
        web=Web(),  # type: ignore[arg-type]
        audit=None,  # type: ignore[arg-type]
        event_sink=None,  # type: ignore[arg-type]
        local_execution=local_execution,  # type: ignore[arg-type]
        local_driver=None,  # type: ignore[arg-type]
        session_expiry=Expiry(),  # type: ignore[arg-type]
        skills=None,  # type: ignore[arg-type]
        default_workspace_root=None,  # type: ignore[arg-type]
    )

    if raises:
        with pytest.raises(RuntimeError, match="audit finalization"):
            await application.close()
    else:
        await application.close()

    assert remote.closed
    assert local_execution.retries == (3 if raises else failures)


@pytest.mark.asyncio
async def test_application_requires_persisted_session_scope_for_local_tool(tmp_path):
    settings = FleetOpsSettings(
        workspace_root=tmp_path / "workspace",
        artifact_root=tmp_path / "artifacts",
        session_db_path=tmp_path / "sessions.sqlite3",
        credential_store_path=tmp_path / "credentials.json",
        audit_path=tmp_path / "audit" / "audit.jsonl",
        trace_path=tmp_path / "trace" / "runtime.jsonl",
        trace_enabled=False,
        _env_file=None,
    )
    application = build_fleetops_application(
        FakeLLM([], model_id="fake-model"),
        application_settings=settings,
    )
    context, _ = make_context(
        spec=make_spec(
            tool_snapshot=application.runtime.toolset.contracts,
            max_environment="demo",
        ),
        run_id="untrusted-actor",
    )
    context.actor_id = "fleetops-console"
    context.workspace_root = str(application.default_workspace_root)
    context.session_id = "session-1"
    context.session_revision = 1

    await application.start()
    try:
        outcome = (
            await application.runtime.tools.invoke_many(
                (
                    ToolCallIntent(
                        "local",
                        "local_execute_command",
                        json.dumps({"command_text": "Write-Output blocked"}),
                    ),
                ),
                context,
            )
        )[0]
    finally:
        await application.close()

    assert outcome.result.status is ToolStatus.DENIED
    assert outcome.result.error.code == "session_scope_denied"


def test_application_rejects_requested_environment_before_assembly(tmp_path):
    settings = FleetOpsSettings(
        workspace_root=tmp_path / "workspace",
        artifact_root=tmp_path / "artifacts",
        session_db_path=tmp_path / "sessions.sqlite3",
        credential_store_path=tmp_path / "credentials.json",
        audit_path=tmp_path / "audit" / "audit.jsonl",
        trace_path=tmp_path / "trace" / "runtime.jsonl",
        trace_enabled=False,
        _env_file=None,
    )
    with pytest.raises(ValueError, match="Requested environment"):
        build_fleetops_application(
            FakeLLM([], model_id="fake-model"),
            application_settings=settings,
            environment_id="unknown",
        )


def test_application_startup_fails_when_deny_configuration_is_missing(tmp_path):
    settings = FleetOpsSettings(
        deny_patterns_path=tmp_path / "missing-deny-patterns.yaml",
        workspace_root=tmp_path / "workspace",
        artifact_root=tmp_path / "artifacts",
        session_db_path=tmp_path / "sessions.sqlite3",
        credential_store_path=tmp_path / "credentials.json",
        audit_path=tmp_path / "audit" / "audit.jsonl",
        trace_path=tmp_path / "trace" / "runtime.jsonl",
        trace_enabled=False,
        _env_file=None,
    )

    with pytest.raises(FileNotFoundError, match="deny-pattern configuration not found"):
        build_fleetops_application(
            FakeLLM([], model_id="fake-model"),
            application_settings=settings,
        )
