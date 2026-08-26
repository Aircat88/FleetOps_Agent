"""Parse and freeze model-supplied local execution input exactly once."""

from __future__ import annotations

import os
from pathlib import PurePath

from fleetops.application.ports.local_execution import (
    AnalysisCompleteness,
    EffectEvidence,
    FrozenLocalExecution,
    LocalCommandParserPort,
    LocalEffect,
    LocalExecutionAction,
    LocalExecutionAnalysis,
    LocalExecutionSettingsSnapshot,
    LocalPathReference,
    LocalRetentionScope,
    ParsedLocalCommand,
    stable_digest,
)
from fleetops.application.services.workspace_guard import (
    resolve_workspace_working_directory,
)


_SERVICE_COMMANDS = {
    "get-service",
    "restart-service",
    "set-service",
    "start-service",
    "stop-service",
    "sc",
    "sc.exe",
}
_ACCOUNT_COMMANDS = {
    "net",
    "net.exe",
    "new-localgroup",
    "new-localuser",
    "remove-localgroup",
    "remove-localuser",
    "set-localgroup",
    "set-localuser",
}
_REGISTRY_COMMANDS = {"reg", "reg.exe", "regedit", "regedit.exe"}
_HOST_COMMANDS = {
    "bcdedit",
    "bcdedit.exe",
    "diskpart",
    "diskpart.exe",
    "format",
    "format.exe",
    "restart-computer",
    "shutdown",
    "shutdown.exe",
    "stop-computer",
}
_NETWORK_COMMANDS = {
    "curl",
    "curl.exe",
    "ftp",
    "invoke-restmethod",
    "invoke-webrequest",
    "scp",
    "ssh",
    "telnet",
    "wget",
}
_PERSISTENT_COMMANDS = {
    "register-scheduledtask",
    "schtasks",
    "schtasks.exe",
    "start-process",
}
_WORKSPACE_WRITE_COMMANDS = {
    "add-content",
    "copy-item",
    "move-item",
    "new-item",
    "remove-item",
    "rename-item",
    "set-content",
}
_LOW_RISK_COMMANDS = {
    "exit",
    "get-command",
    "get-location",
    "start-sleep",
    "write-host",
    "write-output",
}
_STRUCTURED_READ_COMMANDS = {
    "get-childitem", "get-content", "get-item", "get-command", "get-process",
    "get-service", "select-string", "test-path", "rg",
}
_READONLY_GIT_SUBCOMMANDS = {"status", "diff", "log", "show"}
_VERSION_COMMANDS = {"node", "npm", "npx", "py", "python", "tsc"}
_PATH_SWITCHES = {
    "-destination",
    "-file",
    "-literalpath",
    "-path",
    "-r",
    "--requirement",
    "--prefix",
    "--root",
    "--target",
}


def analyze_local_command(
    parsed: ParsedLocalCommand,
    canonical_cwd: str,
) -> LocalExecutionAnalysis:
    effects: set[LocalEffect] = set()
    paths: list[LocalPathReference] = []
    evidence: list[EffectEvidence] = []
    reasons: list[str] = []
    complete = not parsed.diagnostics and not parsed.has_dynamic_expression
    if parsed.diagnostics:
        reasons.append("parser_diagnostics")
    if parsed.has_dynamic_expression:
        reasons.append("dynamic_expression")
    if not parsed.commands:
        complete = False
        reasons.append("no_command_ast")

    for command_index, command in enumerate(parsed.commands):
        if not command.elements:
            complete = False
            reasons.append("empty_command_segment")
            continue
        if command.invocation_operator != "Unknown":
            complete = False
            reasons.append("dynamic_invocation_operator")

        values = tuple(_unquote(item.text) for item in command.elements)
        executable = _basename(values[0]).lower()
        arguments = values[1:]

        if executable in _STRUCTURED_READ_COMMANDS:
            _record(effects, evidence, LocalEffect.WORKSPACE_READ, command_index, "structured_read_command")
            paths.extend(_powershell_paths(arguments, canonical_cwd, command_index))
        elif executable in _SERVICE_COMMANDS:
            _record(effects, evidence, LocalEffect.SERVICE, command_index, "service_command")
        elif executable in _ACCOUNT_COMMANDS:
            _record(effects, evidence, LocalEffect.ACCOUNT, command_index, "account_command")
        elif executable in _REGISTRY_COMMANDS or any(
            value.upper().startswith(("HKLM:", "HKCU:", "HKCR:", "HKU:", "HKCC:"))
            for value in arguments
        ):
            _record(effects, evidence, LocalEffect.REGISTRY, command_index, "registry_command")
        elif executable in _HOST_COMMANDS:
            _record(effects, evidence, LocalEffect.HOST, command_index, "host_command")
        elif executable in _NETWORK_COMMANDS or any(_is_network(value) for value in arguments):
            _record(effects, evidence, LocalEffect.EXTERNAL_NETWORK, command_index, "network_command")
        elif executable in _PERSISTENT_COMMANDS:
            _record(effects, evidence, LocalEffect.PERSISTENT_PROCESS, command_index, "persistent_process")
        elif _is_pip(values):
            _record(effects, evidence, LocalEffect.DEPENDENCY_CHANGE, command_index, "pip_install")
            _record(effects, evidence, LocalEffect.WORKSPACE_WRITE, command_index, "dependency_workspace_write")
            if not _pip_is_offline(arguments):
                _record(effects, evidence, LocalEffect.EXTERNAL_NETWORK, command_index, "pip_index_access")
            if "--user" in {value.lower() for value in arguments}:
                _record(effects, evidence, LocalEffect.HOST, command_index, "pip_user_install")
            explicit_install_target = any(
                value.lower() in {"--prefix", "--root", "--target"}
                or value.lower().startswith(("--prefix=", "--root=", "--target="))
                for value in arguments
            )
            if not explicit_install_target:
                _record(effects, evidence, LocalEffect.HOST, command_index, "pip_implicit_environment")
            if "--only-binary=:all:" not in {
                value.lower() for value in arguments
            }:
                _record(effects, evidence, LocalEffect.HOST, command_index, "dependency_build_scripts")
            paths.extend(_dependency_paths(arguments, canonical_cwd, command_index))
        elif executable in {"npm", "npm.cmd", "pnpm", "pnpm.cmd", "yarn", "yarn.cmd"}:
            if arguments and arguments[0].lower() in {"install", "i", "ci", "add"}:
                _record(effects, evidence, LocalEffect.DEPENDENCY_CHANGE, command_index, "node_dependency_change")
                _record(effects, evidence, LocalEffect.WORKSPACE_WRITE, command_index, "dependency_workspace_write")
                if not any(value.lower() in {"--offline", "--prefer-offline"} for value in arguments):
                    _record(effects, evidence, LocalEffect.EXTERNAL_NETWORK, command_index, "package_registry_access")
                lowered_arguments = {value.lower() for value in arguments}
                if lowered_arguments & {"-g", "--global", "--location=global"} or any(
                    value.startswith(("-g=", "--global="))
                    for value in lowered_arguments
                ):
                    _record(effects, evidence, LocalEffect.HOST, command_index, "global_dependency_install")
                if "--ignore-scripts" not in lowered_arguments:
                    _record(effects, evidence, LocalEffect.HOST, command_index, "dependency_lifecycle_scripts")
                paths.extend(_dependency_paths(arguments[1:], canonical_cwd, command_index))
            elif arguments and arguments[0].lower() in {"run", "test", "build"}:
                _record(effects, evidence, LocalEffect.WORKSPACE_WRITE, command_index, "workspace_build_command")
            else:
                complete = False
                reasons.append(f"unsupported_command:{executable}")
        elif executable in _WORKSPACE_WRITE_COMMANDS:
            _record(effects, evidence, LocalEffect.WORKSPACE_WRITE, command_index, "workspace_command")
            paths.extend(_powershell_paths(arguments, canonical_cwd, command_index))
        elif executable in {"pytest", "python"}:
            if executable == "python" and not _python_module_is(arguments, "pytest"):
                complete = False
                reasons.append("unsupported_python_invocation")
            else:
                _record(effects, evidence, LocalEffect.WORKSPACE_WRITE, command_index, "test_command")
                paths.extend(_generic_paths(arguments, canonical_cwd, command_index))
        elif executable in {"dotnet", "cargo"} and arguments and arguments[0].lower() in {"build", "test"}:
            _record(effects, evidence, LocalEffect.WORKSPACE_WRITE, command_index, "build_command")
        elif executable == "git" and arguments and arguments[0].lower() in _READONLY_GIT_SUBCOMMANDS:
            _record(effects, evidence, LocalEffect.WORKSPACE_READ, command_index, "git_read")
        elif executable in _VERSION_COMMANDS and arguments and all(
            item.lower() in {"--version", "-v", "version", "--help", "help", "list", "ls", "--depth=0"}
            for item in arguments
        ):
            _record(effects, evidence, LocalEffect.WORKSPACE_READ, command_index, "tool_version_or_list")
        elif executable in _LOW_RISK_COMMANDS:
            _record(effects, evidence, LocalEffect.WORKSPACE_READ, command_index, "low_risk_local_command")
        else:
            complete = False
            reasons.append(f"unsupported_command:{executable or 'blank'}")

        paths.extend(_absolute_paths(arguments, canonical_cwd, command_index))
        for redirection in command.redirections:
            if redirection.ast_type == "MergingRedirectionAst":
                continue
            if (
                redirection.ast_type != "FileRedirectionAst"
                or not redirection.target_text
                or redirection.target_ast_type
                not in {"StringConstantExpressionAst", "ExpandableStringExpressionAst"}
            ):
                complete = False
                reasons.append("unsupported_redirection")
                continue
            _record(
                effects,
                evidence,
                LocalEffect.WORKSPACE_WRITE,
                command_index,
                "file_redirection",
            )
            paths.append(
                _path_reference(
                    redirection.target_text,
                    canonical_cwd,
                    command_index,
                    "file_redirection",
                )
            )

    if not complete:
        effects.add(LocalEffect.UNKNOWN)
    return LocalExecutionAnalysis(
        effects=frozenset(effects),
        path_references=tuple(_unique_paths(paths)),
        evidence=tuple(evidence),
        completeness=(
            AnalysisCompleteness.COMPLETE
            if complete
            else AnalysisCompleteness.INCOMPLETE
        ),
        reason_codes=tuple(dict.fromkeys(reasons)),
    )


def normalize_local_execution(
    *,
    action: str,
    command_text: str,
    working_directory: str | None,
    shell_dialect: str,
    process_id: str | None,
    workspace_root: str | None,
    session_id: str | None,
    source_run_id: str,
    source_call_id: str,
    retention_scope: str,
    settings: LocalExecutionSettingsSnapshot,
    parser: LocalCommandParserPort,
    policy_version: str,
    executor_version: str,
) -> FrozenLocalExecution:
    normalized_action = LocalExecutionAction(action)
    if shell_dialect != "powershell":
        raise ValueError("only the PowerShell dialect is supported")
    if not session_id:
        raise ValueError("local execution requires a Session owner")
    parsed: ParsedLocalCommand | None
    if normalized_action is LocalExecutionAction.START:
        if not command_text.strip():
            raise ValueError("command_text is required when starting a process")
        if process_id is not None:
            raise ValueError("a process ID cannot be supplied when starting")
        requested_cwd = working_directory or workspace_root
        if not requested_cwd:
            raise ValueError("local execution requires a working directory")
        canonical_cwd = (
            resolve_workspace_working_directory(requested_cwd, workspace_root)
            if workspace_root
            else os.path.realpath(os.path.normpath(requested_cwd))
        )
        parsed = parser.parse(command_text)
        analysis = analyze_local_command(parsed, canonical_cwd)
        parser_id = parsed.parser_id
        parser_version = parsed.parser_version
    else:
        if not process_id:
            raise ValueError("a process ID is required to observe or kill")
        canonical_cwd = ""
        command_text = ""
        parsed = None
        analysis = LocalExecutionAnalysis(
            effects=frozenset(),
            path_references=(),
            evidence=(),
            completeness=AnalysisCompleteness.COMPLETE,
            reason_codes=(),
        )
        parser_id = "not-applicable"
        parser_version = "1"

    payload = dict(
        schema_version="frozen-local-execution-v1",
        action=normalized_action,
        shell_dialect=shell_dialect,
        original_command=command_text,
        parsed_command=parsed,
        canonical_cwd=canonical_cwd,
        analysis=analysis,
        session_id=session_id,
        source_run_id=source_run_id,
        source_call_id=source_call_id,
        retention_scope=LocalRetentionScope(retention_scope),
        process_id=process_id,
        settings=settings,
        parser_id=parser_id,
        parser_version=parser_version,
        policy_version=policy_version,
        executor_version=executor_version,
    )
    provisional = FrozenLocalExecution(**payload, execution_digest="0" * 64)
    return provisional.model_copy(
        update={"execution_digest": stable_digest(provisional.digest_payload())}
    )


def _record(
    effects: set[LocalEffect],
    evidence: list[EffectEvidence],
    effect: LocalEffect,
    command_index: int,
    reason_code: str,
) -> None:
    effects.add(effect)
    evidence.append(
        EffectEvidence(
            effect=effect,
            command_index=command_index,
            reason_code=reason_code,
        )
    )


def _is_pip(values: tuple[str, ...]) -> bool:
    executable = _basename(values[0]).lower()
    if executable in {"pip", "pip.exe", "pip3", "pip3.exe"}:
        return len(values) > 1 and values[1].lower() == "install"
    return (
        executable in {"python", "python.exe", "py", "py.exe"}
        and len(values) > 3
        and values[1:3] == ("-m", "pip")
        and values[3].lower() == "install"
    )


def _python_module_is(arguments: tuple[str, ...], module: str) -> bool:
    return len(arguments) >= 2 and arguments[:2] == ("-m", module)


def _pip_is_offline(arguments: tuple[str, ...]) -> bool:
    return "--no-index" in {value.lower() for value in arguments}


def _powershell_paths(
    arguments: tuple[str, ...], cwd: str, command_index: int
) -> list[LocalPathReference]:
    paths: list[LocalPathReference] = []
    lowered = tuple(value.lower() for value in arguments)
    for index, value in enumerate(arguments):
        if lowered[index] in _PATH_SWITCHES and index + 1 < len(arguments):
            paths.append(_path_reference(arguments[index + 1], cwd, command_index, lowered[index]))
    if not paths:
        for value in arguments:
            if not value.startswith("-"):
                paths.append(_path_reference(value, cwd, command_index, "positional_path"))
                break
    return paths


def _dependency_paths(
    arguments: tuple[str, ...], cwd: str, command_index: int
) -> list[LocalPathReference]:
    paths: list[LocalPathReference] = []
    for index, value in enumerate(arguments):
        lowered = value.lower()
        if lowered in _PATH_SWITCHES and index + 1 < len(arguments):
            paths.append(_path_reference(arguments[index + 1], cwd, command_index, lowered))
        elif any(lowered.startswith(f"{switch}=") for switch in _PATH_SWITCHES):
            switch, path = value.split("=", 1)
            if path:
                paths.append(_path_reference(path, cwd, command_index, switch.lower()))
        elif _looks_like_path(value):
            paths.append(_path_reference(value, cwd, command_index, "dependency_path"))
    return paths


def _generic_paths(
    arguments: tuple[str, ...], cwd: str, command_index: int
) -> list[LocalPathReference]:
    return [
        _path_reference(value, cwd, command_index, "generic_path")
        for value in arguments
        if _looks_like_path(value)
    ]


def _absolute_paths(
    arguments: tuple[str, ...], cwd: str, command_index: int
) -> list[LocalPathReference]:
    return [
        _path_reference(value, cwd, command_index, "absolute_path")
        for value in arguments
        if os.path.isabs(value)
    ]


def _path_reference(
    source: str, cwd: str, command_index: int, evidence: str
) -> LocalPathReference:
    expanded = os.path.expandvars(os.path.expanduser(_unquote(source)))
    resolved = expanded if os.path.isabs(expanded) else os.path.join(cwd, expanded)
    return LocalPathReference(
        source=source,
        resolved_path=os.path.realpath(os.path.normpath(resolved)),
        evidence=f"command:{command_index}:{evidence}",
    )


def _unique_paths(paths: list[LocalPathReference]) -> list[LocalPathReference]:
    result: list[LocalPathReference] = []
    seen: set[str] = set()
    for item in paths:
        key = os.path.normcase(item.resolved_path)
        if key not in seen:
            seen.add(key)
            result.append(item)
    return result


def _is_network(value: str) -> bool:
    return value.lower().startswith(("http://", "https://", "git://", "ssh://"))


def _looks_like_path(value: str) -> bool:
    if not value or value.startswith("-") or _is_network(value):
        return False
    return (
        value.startswith((".", "~"))
        or "\\" in value
        or "/" in value
        or bool(PurePath(value).suffix)
    )


def _basename(value: str) -> str:
    return value.replace("\\", "/").rsplit("/", 1)[-1]


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        return value[1:-1]
    return value
