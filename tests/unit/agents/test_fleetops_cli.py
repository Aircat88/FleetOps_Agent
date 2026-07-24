import argparse

import pytest

from fleetops.agents.fleetops.schemas import FleetOpsResponse, FleetOpsResponseStatus
from fleetops.agents.fleetops.session_schemas import SessionTurnResult
from fleetops.application.ports.session_repository import SessionStatus
from fleetops.interfaces import cli
from fleetops.interfaces.cli import _parser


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
