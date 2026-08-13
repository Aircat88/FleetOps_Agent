"""PowerShell parser adapter backed by the official PowerShell AST parser."""

from __future__ import annotations

import atexit
import base64
from collections import OrderedDict
import json
from queue import Empty, Queue
import subprocess
from threading import Lock, Thread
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

_WORKER_SCRIPT = (
    "[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)\n"
    "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)\n"
    "while (($encoded = [Console]::In.ReadLine()) -ne $null) {\n"
    "try {\n"
    "$source = [System.Text.Encoding]::UTF8.GetString("
    "[System.Convert]::FromBase64String($encoded))\n"
    + _PARSER_SCRIPT.replace("$source = [Console]::In.ReadToEnd()\n", "")
    + "\n} catch {\n"
    "[ordered]@{ worker_error = $_.Exception.Message } | "
    "ConvertTo-Json -Compress\n"
    "}\n"
    "}\n"
)


class PowerShellAstParser:
    parser_id = "powershell-system-management-automation"

    def __init__(
        self,
        *,
        executable: str = "pwsh.exe",
        timeout_seconds: float = 5.0,
        output_limit_chars: int = 1_000_000,
        cache_size: int = 128,
    ) -> None:
        if timeout_seconds <= 0 or output_limit_chars <= 0 or cache_size <= 0:
            raise ValueError("PowerShell parser limits must be positive")
        self._executable = executable
        self._timeout_seconds = timeout_seconds
        self._output_limit_chars = output_limit_chars
        self._cache_size = cache_size
        self._parser_version = "unprobed"
        self._cache: OrderedDict[str, ParsedLocalCommand] = OrderedDict()
        self._lock = Lock()
        self._worker: subprocess.Popen[str] | None = None
        self._responses: Queue[str | None] | None = None
        atexit.register(self.close)

    @property
    def parser_version(self) -> str:
        return self._parser_version

    def parse(self, command_text: str) -> ParsedLocalCommand:
        if not command_text.strip():
            raise ValueError("PowerShell command must not be blank")
        with self._lock:
            cached = self._cache.get(command_text)
            if cached is not None:
                self._cache.move_to_end(command_text)
                return cached
            payload_text = self._request(command_text)
        try:
            payload: dict[str, Any] = json.loads(payload_text)
        except (TypeError, ValueError) as exc:
            raise ValueError("PowerShell AST parser returned invalid JSON") from exc
        if payload.get("worker_error"):
            raise ValueError("PowerShell AST parser failed")

        version = str(payload.get("parser_version", "")).strip()
        if not version:
            raise ValueError("PowerShell AST parser version is missing")
        self._parser_version = version
        parsed = ParsedLocalCommand(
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
        with self._lock:
            self._cache[command_text] = parsed
            self._cache.move_to_end(command_text)
            while len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
        return parsed

    def close(self) -> None:
        with self._lock:
            self._stop_worker()

    def _request(self, command_text: str) -> str:
        worker, responses = self._ensure_worker()
        assert worker.stdin is not None
        encoded = base64.b64encode(command_text.encode("utf-8")).decode("ascii")
        try:
            worker.stdin.write(encoded + "\n")
            worker.stdin.flush()
            response = responses.get(timeout=self._timeout_seconds)
        except (BrokenPipeError, OSError, Empty) as exc:
            self._stop_worker()
            raise ValueError("PowerShell AST parser is unavailable") from exc
        if response is None:
            self._stop_worker()
            raise ValueError("PowerShell AST parser failed")
        if len(response) > self._output_limit_chars:
            raise ValueError("PowerShell AST parser output exceeded its limit")
        return response

    def _ensure_worker(self) -> tuple[subprocess.Popen[str], Queue[str | None]]:
        if self._worker is not None and self._worker.poll() is None:
            assert self._responses is not None
            return self._worker, self._responses
        try:
            worker = subprocess.Popen(
                [
                    self._executable,
                    "-NoLogo",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    _WORKER_SCRIPT,
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (FileNotFoundError, OSError) as exc:
            raise ValueError("PowerShell AST parser is unavailable") from exc
        responses: Queue[str | None] = Queue()
        assert worker.stdout is not None
        Thread(
            target=self._read_worker,
            args=(worker, responses),
            name="fleetops-powershell-parser",
            daemon=True,
        ).start()
        self._worker = worker
        self._responses = responses
        return worker, responses

    @staticmethod
    def _read_worker(
        worker: subprocess.Popen[str], responses: Queue[str | None]
    ) -> None:
        assert worker.stdout is not None
        for line in worker.stdout:
            responses.put(line.rstrip("\r\n"))
        responses.put(None)

    def _stop_worker(self) -> None:
        worker = self._worker
        self._worker = None
        self._responses = None
        if worker is None or worker.poll() is not None:
            return
        try:
            worker.terminate()
            worker.wait(timeout=1.0)
        except (OSError, subprocess.TimeoutExpired):
            try:
                worker.kill()
            except OSError:
                pass
