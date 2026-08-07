"""PowerShell parser adapter backed by the official PowerShell AST parser."""

from __future__ import annotations

import json
import subprocess
from typing import Any

from fleetops.application.ports.local_execution import (
    ParsedCommandElement,
    ParsedCommandSegment,
    ParsedLocalCommand,
    ParsedRedirection,
)


_PARSER_SCRIPT = r"""
$source = [Console]::In.ReadToEnd()
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseInput(
    $source,
    [ref]$tokens,
    [ref]$errors
)
$commands = @(
    $ast.FindAll(
        { param($node) $node -is [System.Management.Automation.Language.CommandAst] },
        $true
    ) | ForEach-Object {
        [ordered]@{
            elements = @(
                $_.CommandElements | ForEach-Object {
                    [ordered]@{
                        text = $_.Extent.Text
                        ast_type = $_.GetType().Name
                    }
                }
            )
            invocation_operator = [string]$_.InvocationOperator
            redirections = @(
                $_.Redirections | ForEach-Object {
                    $location = $null
                    if ($_ -is [System.Management.Automation.Language.FileRedirectionAst]) {
                        $location = $_.Location
                    }
                    [ordered]@{
                        ast_type = $_.GetType().Name
                        text = $_.Extent.Text
                        target_text = if ($null -ne $location) { $location.Extent.Text } else { $null }
                        target_ast_type = if ($null -ne $location) { $location.GetType().Name } else { $null }
                        append = if ($_ -is [System.Management.Automation.Language.FileRedirectionAst]) { $_.Append } else { $false }
                    }
                }
            )
        }
    }
)
$dynamic = @(
    $ast.FindAll(
        {
            param($node)
            $node -is [System.Management.Automation.Language.VariableExpressionAst] -or
            $node -is [System.Management.Automation.Language.SubExpressionAst] -or
            $node -is [System.Management.Automation.Language.ScriptBlockExpressionAst]
        },
        $true
    )
)
[ordered]@{
    parser_version = $PSVersionTable.PSVersion.ToString()
    commands = $commands
    token_kinds = @(
        $tokens |
            Where-Object Kind -ne EndOfInput |
            ForEach-Object { [string]$_.Kind }
    )
    diagnostics = @($errors | ForEach-Object { $_.Message })
    has_dynamic_expression = $dynamic.Count -gt 0
} | ConvertTo-Json -Depth 8 -Compress
"""


class PowerShellAstParser:
    parser_id = "powershell-system-management-automation"

    def __init__(
        self,
        *,
        executable: str = "pwsh.exe",
        timeout_seconds: float = 5.0,
        output_limit_chars: int = 1_000_000,
    ) -> None:
        if timeout_seconds <= 0 or output_limit_chars <= 0:
            raise ValueError("PowerShell parser limits must be positive")
        self._executable = executable
        self._timeout_seconds = timeout_seconds
        self._output_limit_chars = output_limit_chars
        self._parser_version = "unprobed"

    @property
    def parser_version(self) -> str:
        return self._parser_version

    def parse(self, command_text: str) -> ParsedLocalCommand:
        if not command_text.strip():
            raise ValueError("PowerShell command must not be blank")
        try:
            completed = subprocess.run(
                [
                    self._executable,
                    "-NoLogo",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    _PARSER_SCRIPT,
                ],
                input=command_text,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._timeout_seconds,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
            raise ValueError("PowerShell AST parser is unavailable") from exc
        if completed.returncode != 0:
            raise ValueError("PowerShell AST parser failed")
        if len(completed.stdout) > self._output_limit_chars:
            raise ValueError("PowerShell AST parser output exceeded its limit")
        try:
            payload: dict[str, Any] = json.loads(completed.stdout)
        except (TypeError, ValueError) as exc:
            raise ValueError("PowerShell AST parser returned invalid JSON") from exc

        version = str(payload.get("parser_version", "")).strip()
        if not version:
            raise ValueError("PowerShell AST parser version is missing")
        self._parser_version = version
        return ParsedLocalCommand(
            parser_id=self.parser_id,
            parser_version=version,
            commands=tuple(
                ParsedCommandSegment(
                    elements=tuple(
                        ParsedCommandElement(
                            text=str(element.get("text", "")),
                            ast_type=str(element.get("ast_type", "")),
                        )
                        for element in command.get("elements", ())
                    ),
                    invocation_operator=str(
                        command.get("invocation_operator", "Unknown")
                    ),
                    redirections=tuple(
                        ParsedRedirection(
                            ast_type=str(item.get("ast_type", "")),
                            text=str(item.get("text", "")),
                            target_text=(
                                str(item["target_text"])
                                if item.get("target_text") is not None
                                else None
                            ),
                            target_ast_type=(
                                str(item["target_ast_type"])
                                if item.get("target_ast_type") is not None
                                else None
                            ),
                            append=bool(item.get("append", False)),
                        )
                        for item in command.get("redirections", ())
                    ),
                )
                for command in payload.get("commands", ())
            ),
            token_kinds=tuple(str(item) for item in payload.get("token_kinds", ())),
            diagnostics=tuple(str(item) for item in payload.get("diagnostics", ())),
            has_dynamic_expression=bool(payload.get("has_dynamic_expression", False)),
        )
