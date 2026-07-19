from argparse import Namespace

import pytest

from examples.agents.runtime_react import cli
from examples.agents.runtime_react.agent import RuntimeReActAgent
from examples.agents.runtime_react.demo_tools import DemoTargetResolver
from examples.agents.runtime_react.schemas import (
    ReactChatResponse,
    TerminationReason,
)
from fleetops.bootstrap.runtime import build_runtime
from fleetops.config.runtime import RuntimeSettings
from fleetops.llm.errors import LLMCallError, LLMErrorCategory, LLMErrorInfo
from fleetops.security.redaction import SecretRedactor
from fleetops.testing.fake_llm import FakeLLM
from fleetops.testing.fake_ports import (
    MemoryAuditPort,
    MemoryEvidencePort,
    StaticPolicy,
)


@pytest.mark.asyncio
async def test_interactive_cli_reuses_explicit_bounded_history(monkeypatch):
    scripted_inputs = iter(("first", "second", "third", "/exit"))
    captured_history = []
    session = object()

    monkeypatch.setattr("builtins.input", lambda prompt: next(scripted_inputs))
    monkeypatch.setattr(cli, "build_demo_session", lambda **kwargs: session)
    monkeypatch.setattr(cli, "_print_response", lambda response: None)

    async def fake_run_turn(actual_session, query, history):
        assert actual_session is session
        captured_history.append((query, history))
        return ReactChatResponse(
            answer=f"reply:{query}",
            termination_reason=TerminationReason.ANSWERED,
        )

    monkeypatch.setattr(cli, "run_turn", fake_run_turn)
    args = Namespace(
        environment="demo",
        actor="test-user",
        no_tools=True,
        history_turns=1,
    )

    result = await cli.run_interactive(args)

    assert result == 0
    assert captured_history[0] == ("first", ())
    second_history = captured_history[1][1]
    assert [(turn.role, turn.content) for turn in second_history] == [
        ("user", "first"),
        ("assistant", "reply:first"),
    ]
    third_history = captured_history[2][1]
    assert [(turn.role, turn.content) for turn in third_history] == [
        ("user", "second"),
        ("assistant", "reply:second"),
    ]


@pytest.mark.asyncio
async def test_run_turn_surfaces_safe_llm_failure_category():
    llm = FakeLLM(
        [
            LLMCallError(
                LLMErrorInfo(
                    category=LLMErrorCategory.INVALID_REQUEST,
                    safe_message="provider rejected request",
                    retryable=False,
                    status_code=400,
                )
            )
        ]
    )
    bundle = build_runtime(
        llm,
        RuntimeSettings(),
        (),
        StaticPolicy(),
        DemoTargetResolver(),
        MemoryAuditPort(),
        MemoryEvidencePort(),
        SecretRedactor(),
    )
    session = cli.DemoSession(
        bundle=bundle,
        agent=RuntimeReActAgent.create(bundle.runtime),
        environment_id="demo",
        actor_id="test-user",
    )

    with pytest.raises(RuntimeError, match="invalid_request, HTTP 400"):
        await cli.run_turn(session, "hello", ())
