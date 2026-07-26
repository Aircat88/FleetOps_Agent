import pytest

from fleetops.application.ports.command_parser import CommandParseError, ShellDialect
from fleetops.infrastructure.shell.tree_sitter_bash import TreeSitterBashParser


def test_tree_sitter_parser_returns_stable_protocol_neutral_structure():
    parser = TreeSitterBashParser()
    first = parser.parse("printf '%s\\n' ok | grep ok && test -f /tmp/ready", ShellDialect.BASH)
    second = parser.parse("printf '%s\\n' ok | grep ok && test -f /tmp/ready", ShellDialect.BASH)

    assert first == second
    assert tuple(segment.executable for segment in first.segments) == (
        "printf",
        "grep",
        "test",
    )
    assert first.operators == ("|", "&&")
    assert first.path_scope == ("/tmp/ready",)
    assert first.parser_id == "tree-sitter-bash"


@pytest.mark.parametrize(
    "command",
    (
        "echo $(id)",
        "source ./runtime.sh",
        "printf x || touch /tmp/x",
        "printf x &",
        "printf x; touch /tmp/x",
    ),
)
def test_tree_sitter_parser_fails_closed_for_dynamic_or_unsupported_syntax(command):
    with pytest.raises(CommandParseError):
        TreeSitterBashParser().parse(command, ShellDialect.BASH)
