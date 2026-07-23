import pytest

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
