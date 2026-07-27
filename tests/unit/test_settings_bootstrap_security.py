from __future__ import annotations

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
from fleetops.config.llm import LLMSettings
from fleetops.config.runtime import RuntimeSettings
from fleetops.security.redaction import SecretRedactor
from fleetops.testing.fake_event_sink import MemoryEventSink
from fleetops.testing.fake_llm import FakeLLM
from fleetops.testing.fake_ports import (
    FakeRedactor,
    MemoryAuditPort,
    MemoryEvidencePort,
    StaticPolicy,
    StaticTargetResolver,
)
from fleetops.tools.builtin.fleetops_request_user_input import RequestUserInputTool
from fleetops.tools.core.registry import ToolRegistry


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
        MemoryEvidencePort(),
        FakeRedactor(),
        environment_id="demo",
    )


def spec(tool_names=("fleetops_request_user_input",), **overrides):
    values = dict(
        agent_id="agent",
        agent_version="v1",
        workflow_id="workflow",
        workflow_version="v1",
        environment_id="demo",
        model_id="fake-model",
        tool_names=tool_names,
        prompt_version="p1",
        policy_version="test-policy-v1",
    )
    values.update(overrides)
    return RunSpec(**values)


def test_llm_settings_accept_configured_model_and_hide_secret():
    settings = LLMSettings(
        api_key=SecretStr("super-secret"),
        base_url="https://api.example.test/v1",
        model="provider-model-a",
        tool_calling=False,
    )
    assert settings.model == "provider-model-a"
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
        "FLEETOPS_RUNTIME_MAX_STEPS=7\n",
        encoding="utf-8",
    )
    assert LLMSettings().model == "provider-model-b"
    assert RuntimeSettings().max_steps == 7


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
        new_run_context(built, "actor", spec(tool_names=()), MemoryEventSink())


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
