"""Fail-closed Bash subset parser backed by Tree-sitter."""

from __future__ import annotations

from pathlib import PurePosixPath
import shlex

from tree_sitter import Language, Node, Parser
import tree_sitter_bash

from fleetops.application.ports.command_parser import (
    CommandParseError,
    CommandParser,
    CommandRedirect,
    CommandSegment,
    ParsedCommand,
    ShellDialect,
)


_UNSUPPORTED_NODES = frozenset(
    {
        "arithmetic_expansion",
        "brace_expression",
        "case_statement",
        "command_substitution",
        "c_style_for_statement",
        "do_group",
        "for_statement",
        "function_definition",
        "heredoc_body",
        "heredoc_redirect",
        "if_statement",
        "process_substitution",
        "subshell",
        "variable_assignment",
        "while_statement",
    }
)
_ALLOWED_OPERATORS = frozenset({"|", "&&"})
_REJECTED_OPERATORS = frozenset({"||", ";", "&", "|&"})
_REDIRECT_OPERATORS = frozenset({">", ">>", "<"})


class TreeSitterBashParser(CommandParser):
    parser_id = "tree-sitter-bash"
    version = "0.25.1/fleetops-bash-subset-v1"

    def __init__(self) -> None:
        self._parser = Parser(Language(tree_sitter_bash.language()))

    def parse(self, command_text: str, dialect: ShellDialect) -> ParsedCommand:
        if dialect is not ShellDialect.BASH:
            raise CommandParseError(
                "unsupported_shell_dialect", "Shell dialect is not supported"
            )
        if not command_text.strip() or "\x00" in command_text:
            raise CommandParseError("invalid_shell_text", "Shell command is empty or invalid")
        source = command_text.encode("utf-8")
        tree = self._parser.parse(source)
        root = tree.root_node
        if root.has_error or root.type != "program" or len(root.named_children) != 1:
            raise CommandParseError(
                "shell_parse_failed", "Shell command could not be parsed unambiguously"
            )

        nodes = tuple(self._walk(root))
        if any(node.type in _UNSUPPORTED_NODES for node in nodes):
            raise CommandParseError(
                "unsupported_shell_syntax", "Shell command uses unsupported dynamic syntax"
            )
        if any(node.type in {"simple_expansion", "expansion"} for node in nodes):
            raise CommandParseError(
                "unsupported_shell_expansion", "Shell expansion is not supported"
            )

        operators = tuple(
            node.type
            for node in nodes
            if not node.is_named and node.type in (_ALLOWED_OPERATORS | _REJECTED_OPERATORS)
        )
        if any(operator not in _ALLOWED_OPERATORS for operator in operators):
            raise CommandParseError(
                "unsupported_shell_operator", "Shell operator is not supported"
            )

        segments = tuple(
            self._segment(node, source) for node in nodes if node.type == "command"
        )
        if not segments:
            raise CommandParseError("shell_parse_failed", "Shell command has no executable")

        redirects = tuple(
            self._redirect(node, source)
            for node in nodes
            if node.type == "file_redirect"
        )
        paths = []
        for segment in segments:
            paths.extend(
                argument
                for argument in segment.arguments
                if self._looks_like_path(argument)
            )
        paths.extend(redirect.destination for redirect in redirects)
        return ParsedCommand(
            command_text=command_text,
            shell_dialect=dialect,
            segments=segments,
            operators=operators,
            redirects=redirects,
            path_scope=tuple(dict.fromkeys(paths)),
            permission_patterns=tuple(segment.canonical_text for segment in segments),
            parser_id=self.parser_id,
            parser_version=self.version,
        )

    @staticmethod
    def _walk(root: Node):
        stack = [root]
        while stack:
            node = stack.pop()
            yield node
            stack.extend(reversed(node.children))

    @staticmethod
    def _segment(node: Node, source: bytes) -> CommandSegment:
        text = source[node.start_byte : node.end_byte].decode("utf-8")
        try:
            argv = tuple(shlex.split(text, posix=True))
        except ValueError as exc:
            raise CommandParseError(
                "shell_tokenization_failed", "Shell command tokens are invalid"
            ) from exc
        if not argv:
            raise CommandParseError("shell_parse_failed", "Shell command has no executable")
        if PurePosixPath(argv[0]).name in {"eval", "source", ".", "bash", "sh"}:
            raise CommandParseError(
                "unsupported_shell_executable",
                "Dynamic or nested Shell execution is not supported",
            )
        return CommandSegment(argv[0], argv[1:], shlex.join(argv))

    @staticmethod
    def _redirect(node: Node, source: bytes) -> CommandRedirect:
        operator = next(
            (
                child.type
                for child in node.children
                if not child.is_named and child.type in _REDIRECT_OPERATORS
            ),
            None,
        )
        destination = node.child_by_field_name("destination")
        if operator is None or destination is None:
            raise CommandParseError(
                "unsupported_shell_redirect", "Shell redirection is not supported"
            )
        value = source[destination.start_byte : destination.end_byte].decode("utf-8")
        try:
            tokens = shlex.split(value, posix=True)
        except ValueError as exc:
            raise CommandParseError(
                "unsupported_shell_redirect", "Shell redirect target is invalid"
            ) from exc
        if len(tokens) != 1:
            raise CommandParseError(
                "unsupported_shell_redirect", "Shell redirect target is ambiguous"
            )
        return CommandRedirect(operator, tokens[0])

    @staticmethod
    def _looks_like_path(value: str) -> bool:
        return value.startswith(("/", "./", "../", "~/")) or PurePosixPath(value).is_absolute()
