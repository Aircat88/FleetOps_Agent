from fleetops.console.commands import (
    CommandParseError,
    DEFAULT_COMMAND_REGISTRY,
    ParsedCommand,
)
from fleetops.console.view_model import ConsoleUiReducer, SessionSelected


def test_parser_preserves_arguments_and_is_case_insensitive():
    parsed = DEFAULT_COMMAND_REGISTRY.parse("  /ReSuMe Session-AbC  ")
    assert isinstance(parsed, ParsedCommand)
    assert parsed.spec.name == "resume"
    assert parsed.argument == "Session-AbC  "


def test_unknown_slash_returns_suggestion_instead_of_prompt():
    parsed = DEFAULT_COMMAND_REGISTRY.parse("/mdoe full-auto")
    assert isinstance(parsed, CommandParseError)
    assert parsed.message == "Unknown command /mdoe. Did you mean /mode?"


def test_bare_quit_is_not_a_local_command_and_aliases_share_help():
    assert DEFAULT_COMMAND_REGISTRY.parse("quit") is None
    parsed = DEFAULT_COMMAND_REGISTRY.parse("/back")
    assert isinstance(parsed, ParsedCommand)
    assert parsed.spec.name == "quit"
    assert "/back" in DEFAULT_COMMAND_REGISTRY.help_text("quit")


def test_availability_uses_the_same_spec_as_parser():
    parsed = DEFAULT_COMMAND_REGISTRY.parse("/history")
    assert isinstance(parsed, ParsedCommand)
    state = ConsoleUiReducer().state
    assert DEFAULT_COMMAND_REGISTRY.available(parsed.spec, state)[0] is False
    reducer = ConsoleUiReducer(state)
    state = reducer.reduce(SessionSelected("s", 1, "demo", "D:/work", "approval_required", "m"))
    assert DEFAULT_COMMAND_REGISTRY.available(parsed.spec, state)[0] is True


def test_usage_and_storage_are_distinct_session_commands():
    usage = DEFAULT_COMMAND_REGISTRY.parse("/usage")
    storage = DEFAULT_COMMAND_REGISTRY.parse("/storage")
    assert isinstance(usage, ParsedCommand)
    assert isinstance(storage, ParsedCommand)
    assert usage.spec.handler == "usage"
    assert storage.spec.handler == "storage"
    assert "model usage" in usage.spec.description.casefold()
    assert "storage usage" in storage.spec.description.casefold()
