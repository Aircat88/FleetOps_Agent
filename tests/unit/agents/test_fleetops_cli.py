import argparse
from datetime import datetime, timedelta, timezone

import pytest

from fleetops.agents.fleetops.schemas import FleetOpsResponse, FleetOpsResponseStatus
from fleetops.agents.fleetops.session_schemas import SessionTurnResult
from fleetops.application.ports.session_repository import SessionStatus
from fleetops.interfaces import cli
from fleetops.interfaces.cli import _parser
from fleetops.application.services.action_plan_service import ActionPlan


def test_cli_exposes_product_ask_and_chat_without_legacy_diagnose_commands():
    parser = _parser()
    ask = parser.parse_args(["ask", "list hosts"])
    chat = parser.parse_args(["chat", "--environment", "demo"])

    assert ask.command == "ask"
    assert ask.query == "list hosts"
    assert chat.command == "chat"
    with pytest.raises(SystemExit):
        parser.parse_args(["diagnose", "service failed"])


@pytest.mark.asyncio
async def test_formal_ask_prints_continuation_contract_and_memory_limit(
    monkeypatch, capsys
):
    result = SessionTurnResult(
        session_id="s-1",
        revision=2,
        run_id="run-1",
        session_status=SessionStatus.OPEN,
        response=FleetOpsResponse(
            status=FleetOpsResponseStatus.ANSWERED,
            answer="done",
        ),
    )

    async def fake_run_session_request(query, environment):
        assert (query, environment) == ("hello", "demo")
        return result

    monkeypatch.setattr(cli, "run_session_request", fake_run_session_request)
    exit_code = await cli._async_main(
        argparse.Namespace(command="ask", query="hello", environment="demo")
    )
    captured = capsys.readouterr()

    assert exit_code == 0
    assert '"session_id": "s-1"' in captured.out
    assert '"revision": 2' in captured.out
    assert "in-memory only" in captured.err


def test_action_plan_renderer_shows_exact_commands_canary_verification_and_hash():
    now = datetime.now(timezone.utc)
    plan = ActionPlan(
        plan_id="plan-1",
        created_at=now,
        expires_at=now + timedelta(minutes=10),
        actor_id="fleetops-chat",
        session_id="session-1",
        session_revision=1,
        environment_id="demo",
        source_run_id="run-1",
        source_call_id="call-1",
        tool_name="linux_execute_controlled_commands",
        target_ids=("app-01",),
        validated_arguments={
            "goal": "restore order-service",
            "service_id": "order-service",
            "expected_impact": "brief restart",
            "batches": [
                {
                    "batch_id": "canary",
                    "target_ids": ["app-01"],
                    "write_steps": [
                        {
                            "target_id": "app-01",
                            "command_text": "exact command --arg",
                            "working_directory": "/home/fleetops",
                            "timeout_seconds": 10,
                        }
                    ],
                    "verification_steps": [
                        {
                            "target_id": "app-01",
                            "argv": ["pgrep", "-x", "service"],
                            "assertion": {"expected_exit_status": 0},
                        }
                    ],
                }
            ],
        },
        permission_snapshot={},
        tool_schema_hash="1" * 64,
        policy_version="policy-v1",
        executor_version="executor-v1",
        action_plan_hash="2" * 64,
    )

    rendered = cli.render_action_plan(plan)

    assert "批次 1（canary）" in rendered
    assert "command: exact command --arg" in rendered
    assert "cwd: /home/fleetops" in rendered
    assert '"argv":["pgrep","-x","service"]' in rendered
    assert f"hash: {plan.action_plan_hash}" in rendered
