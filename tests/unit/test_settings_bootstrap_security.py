from __future__ import annotations

import pytest
from pydantic import BaseModel, SecretStr, ValidationError

from fleetops.agent_runtime.run_context import RunSpec
from fleetops.agent_runtime.tools.invoker import ToolHandlerOutput
from fleetops.agent_runtime.tools.types import (
    ToolDefinition,
    ToolRegistration,
    ToolRisk,
)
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


class Input(BaseModel):
    target_id: str


class Output(BaseModel):
    value: str


async def handler(request, execution):
    del request, execution
    return ToolHandlerOutput(data={"value": "ok"}, model_text="ok")


def definition(name="abc_tool"):
    return ToolDefinition(
        name=name,
        description="test",
        input_model=Input,
        output_model=Output,
        read_only=True,
        concurrency_safe=True,
        exclusive=False,
        idempotent=True,
        risk=ToolRisk.LOW,
        timeout_seconds=1,
    )


def bundle(registrations=None):
    registrations = registrations or (ToolRegistration(definition(), handler),)
    return build_runtime(
        FakeLLM([], model_id="fake-model"),
        RuntimeSettings(),
        registrations,
        StaticPolicy(),
        StaticTargetResolver({"app-01"}),
        MemoryAuditPort(),
        MemoryEvidencePort(),
        FakeRedactor(),
    )


def spec(tool_names=("abc_tool",), **overrides):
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
        LLMSettings(
            api_key="x",
            base_url="https://example.test",
            tool_calling=False,
            model="   ",
        )


def test_settings_load_llm_and_runtime_values_from_dotenv(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        "\n".join(
            (
                "FLEETOPS_LLM_ADAPTER=openai_compatible",
                "FLEETOPS_LLM_MODEL=provider-model-b",
                "FLEETOPS_LLM_API_KEY=dotenv-secret",
                "FLEETOPS_LLM_BASE_URL=https://api.example.test/v1",
                "FLEETOPS_LLM_TOOL_CALLING=false",
                "FLEETOPS_RUNTIME_MAX_STEPS=7",
            )
        ),
        encoding="utf-8",
    )
    settings = LLMSettings()
    runtime = RuntimeSettings()
    assert settings.adapter == "openai_compatible"
    assert settings.model == "provider-model-b"
    assert settings.base_url == "https://api.example.test/v1"
    assert settings.api_key.get_secret_value() == "dotenv-secret"
    assert runtime.max_steps == 7


def test_build_llm_client_uses_the_configured_model():
    settings = LLMSettings(
        model="gpt-compatible-model",
        api_key="test-key",
        base_url="https://api.example.test/v1",
        tool_calling=False,
    )
    client = build_llm_client(settings)
    assert client.model_id == "gpt-compatible-model"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_steps": 0},
        {"max_tokens": 0},
        {"max_concurrent_tools": 0},
    ],
)
def test_runtime_settings_reject_invalid_limits(kwargs):
    with pytest.raises(ValidationError):
        RuntimeSettings(**kwargs)


def test_build_runtime_consumes_generator_once_and_freezes_snapshot():
    registrations = (item for item in (ToolRegistration(definition(), handler),))
    built = bundle(registrations)
    assert built.toolset.names == ("abc_tool",)
    assert built.model_id == "fake-model"
    assert built.policy_version == "test-policy-v1"


def test_build_runtime_rejects_duplicate_tool_definitions():
    duplicate = (
        ToolRegistration(definition(), handler),
        ToolRegistration(definition(), handler),
    )
    with pytest.raises(ValueError, match="Duplicate tool"):
        bundle(duplicate)


def test_new_run_contexts_are_isolated_and_snapshot_mismatch_fails():
    built = bundle()
    first = new_run_context(built, "actor", spec(), MemoryEventSink(), run_id="a")
    second = new_run_context(built, "actor", spec(), MemoryEventSink(), run_id="b")
    assert first.budget is not second.budget
    assert first.cancellation is not second.cancellation
    assert first.events is not second.events
    with pytest.raises(BootstrapConfigurationError):
        new_run_context(
            built,
            "actor",
            spec(model_id="other-model"),
            MemoryEventSink(),
        )
    with pytest.raises(BootstrapConfigurationError):
        new_run_context(built, "actor", spec(tool_names=()), MemoryEventSink())
    with pytest.raises(BootstrapConfigurationError):
        new_run_context(
            built,
            "actor",
            spec(policy_version="other-policy"),
            MemoryEventSink(),
        )


def test_secret_redactor_handles_fixed_bearer_api_key_and_private_key():
    redactor = SecretRedactor(("fixed-secret",))
    text = """fixed-secret Bearer abc.def api_key=hello
-----BEGIN PRIVATE KEY-----
private-material
-----END PRIVATE KEY-----"""
    result = redactor.redact(text)
    assert "fixed-secret" not in result
    assert "abc.def" not in result
    assert "hello" not in result
    assert "private-material" not in result
    assert result.count("[REDACTED") >= 3
