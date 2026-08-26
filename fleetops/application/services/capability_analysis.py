"""Normalize protocol-shaped Tool inputs into permission requests."""

from __future__ import annotations

import re
import shlex
from pathlib import PurePosixPath
from typing import Callable, NoReturn
from urllib.parse import urlsplit

from pydantic import BaseModel

from fleetops.application.ports.command_parser import (
    CommandParseError,
    CommandParser,
    ShellDialect,
)
from fleetops.application.ports.local_execution import (
    LocalCommandParserPort,
    LocalExecutionSettingsSnapshot,
    local_actual_effect,
)
from fleetops.application.ports.policy import (
    CapabilityClause,
    CapabilityProtocol,
    EffectClass,
    PermissionRequest,
    PlanStage,
    ResourceKind,
    ResourceRef,
)
from fleetops.application.services.inventory_service import InventoryService
from fleetops.application.services.local_execution import normalize_local_execution
from fleetops.application.services.verification_catalog import VerificationCatalog, VerificationCatalogError


_EXECUTABLE_PATTERN = re.compile(
    r"^(?:/(?:usr/)?(?:s?bin)/)?[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$"
)
_BLOCKED_EXECUTABLES = frozenset(
    {
        "apk", "apt", "apt-get", "ash", "awk", "bash", "busybox", "chattr",
        "chgrp", "chmod", "chown", "cp", "curl", "dash", "dd", "dnf",
        "docker", "env", "eval", "fdisk", "git", "halt", "install", "iptables",
        "kill", "killall", "kubectl", "ln", "login", "make", "mkfs", "mkdir",
        "mount", "mv", "nc", "netcat", "nft", "nice", "node", "nohup", "npm",
        "nsenter", "passwd", "perl", "pip", "pip3", "pkill", "poweroff", "python",
        "python3", "reboot", "rm", "rmdir", "rpm", "rsync", "ruby", "scp", "sed",
        "service", "sftp", "sh", "shutdown", "socat", "ssh", "su", "sudo",
        "systemctl", "tar", "tee", "telnet", "timeout", "touch", "truncate",
        "umount", "unshare", "useradd", "userdel", "usermod", "vi", "vim", "wget",
        "xargs", "yum", "zsh",
    }
)
_SHELL_META = re.compile(r"(?:\$\(|`|\n|\r|\x00)")
_SENSITIVE_PATH = re.compile(
    r"(?:^|/)(?:\.ssh|\.env|shadow|gshadow|sudoers)(?:$|/)|"
    r"^/(?:root|run/secrets|var/run/secrets)(?:$|/)|"
    r"^/proc/(?:self|\d+)/(?:environ|mem)(?:$|/)",
    re.IGNORECASE,
)
_SHELL_OPERATORS = frozenset({";", "&&", "||", "|", "&", ">", ">>", "<", "<<"})
_PATH_GLOB = re.compile(r"[*?\[\]{}]")
_PROGRAM_PATTERN_OPTIONS = {
    "find": frozenset({"-name", "-iname", "-path", "-ipath", "-regex", "-iregex"}),
}
_CURL_FLAG_OPTIONS = frozenset(
    {"-f", "--fail", "--fail-with-body", "-I", "--head", "-s", "--silent", "-S", "--show-error"}
)
_CURL_TIMEOUT_OPTIONS = frozenset({"--connect-timeout", "--max-time"})
_CURL_OUTPUT_OPTIONS = frozenset({"-o", "--output"})
_CURL_WRITE_OUT_OPTIONS = frozenset({"-w", "--write-out"})


class CapabilityAnalysisError(ValueError):
    def __init__(self, code: str, safe_message: str) -> None:
        self.code = code
        self.safe_message = safe_message
        super().__init__(safe_message)


class FleetOpsPermissionRequestFactory:
    """Translate protocol inputs without branching on concrete Tool names."""

    executor_version = "fleetops-tool-executor-v4"

    def __init__(
        self,
        parser: CommandParser,
        *,
        policy_version: str,
        inventory: InventoryService | None = None,
        local_command_parser: LocalCommandParserPort | None = None,
        local_execution_settings: LocalExecutionSettingsSnapshot | None = None,
        verification_catalog: VerificationCatalog | None = None,
    ) -> None:
        self._parser = parser
        self._policy_version = policy_version
        self._inventory = inventory
        self._local_command_parser = local_command_parser
        self._local_execution_settings = local_execution_settings
        self._verification_catalog = verification_catalog

    def build(
        self,
        *,
        actor_id: str,
        environment_id: str,
        protocol: CapabilityProtocol,
        target_ids: tuple[str, ...],
        validated_input: BaseModel,
        read_only: bool,
        risk: str,
        timeout_seconds: float,
        concurrency_safe: bool,
        tool_name: str,
        tool_schema_hash: str,
        tool_binding_hash: str | None = None,
        workspace_root: str | None = None,
        session_id: str | None = None,
        source_run_id: str | None = None,
        source_call_id: str | None = None,
    ) -> PermissionRequest:
        local_execution = None
        if protocol is CapabilityProtocol.SHELL_ARGV:
            clauses = self._readonly_clauses(validated_input)
            service_ids: tuple[str, ...] = ()
            inventory_snapshot_id = None
        elif protocol is CapabilityProtocol.CONTROLLED_SHELL:
            clauses, service_ids, inventory_snapshot_id = self._controlled_clauses(
                validated_input, target_ids
            )
        elif protocol is CapabilityProtocol.REMOTE_SHELL:
            command = str(getattr(validated_input, "command", ""))
            working_directory = getattr(validated_input, "working_directory", None)
            timeout = float(getattr(validated_input, "timeout_seconds", timeout_seconds))
            clauses = tuple(
                CapabilityClause(
                    stage=PlanStage.WRITE, batch_id="remote-execute",
                    step_id="command", target_id=target_id,
                    effect_class=EffectClass.WRITE, normalized_pattern=command,
                    path_scope=(), timeout_seconds=timeout,
                    working_directory=working_directory,
                    model_declared_purpose=str(getattr(validated_input, "description", "")),
                )
                for target_id in target_ids
            )
            service_ids = ()
            inventory_snapshot_id = None
        elif protocol is CapabilityProtocol.LOCAL_SHELL:
            command_text = str(getattr(validated_input, "command_text", ""))
            working_directory = getattr(validated_input, "working_directory", None)
            if tool_name == "run_verification":
                if self._verification_catalog is None:
                    raise CapabilityAnalysisError("verification_unavailable", "Verification catalog is not configured")
                try:
                    declaration = self._verification_catalog.resolve(
                        workspace_root,
                        command_id=str(getattr(validated_input, "command_id", "")),
                        kind=str(getattr(validated_input, "kind", "")),
                    )
                except VerificationCatalogError as exc:
                    raise CapabilityAnalysisError(exc.code, exc.safe_message) from exc
                command_text = declaration.command
                working_directory = declaration.working_directory
            process_id = getattr(validated_input, "process_id", None)
            action = getattr(validated_input, "action", None) or (
                "observe" if process_id is not None else "start"
            )
            if self._local_command_parser is None or self._local_execution_settings is None:
                raise CapabilityAnalysisError(
                    "local_parser_unavailable",
                    "Local PowerShell parsing is not configured",
                )
            try:
                local_execution = normalize_local_execution(
                    action=action,
                    command_text=command_text,
                    working_directory=working_directory,
                    shell_dialect=str(getattr(validated_input, "shell_dialect", "powershell")),
                    process_id=process_id,
                    workspace_root=workspace_root,
                    session_id=session_id,
                    source_run_id=source_run_id or "unknown-run",
                    source_call_id=source_call_id or "unknown-call",
                    retention_scope=str(getattr(validated_input, "retention_scope", "run")),
                    settings=self._local_execution_settings,
                    parser=self._local_command_parser,
                    policy_version=self._policy_version,
                    executor_version=self.executor_version,
                )
            except (TypeError, ValueError) as exc:
                raise CapabilityAnalysisError("invalid_local_execution", str(exc)) from exc
            clauses = tuple(
                CapabilityClause(
                    stage=None,
                    batch_id=None,
                    step_id=None,
                    target_id=target_id,
                    effect_class=EffectClass(local_actual_effect(local_execution)),
                    normalized_pattern=(
                        local_execution.original_command
                        or f"local_process:{local_execution.action.value}"
                    ),
                    path_scope=(
                        (
                            local_execution.canonical_cwd,
                            *(item.resolved_path for item in local_execution.analysis.path_references),
                        )
                        if local_execution.canonical_cwd
                        else ()
                    ),
                    timeout_seconds=timeout_seconds,
                    working_directory=local_execution.canonical_cwd or None,
                    model_declared_purpose=local_execution.action.value,
                )
                for target_id in (target_ids or (None,))
            )
            service_ids = ()
            inventory_snapshot_id = None
        else:
            effect = (
                EffectClass.NONE
                if protocol is CapabilityProtocol.INTERNAL and read_only
                else EffectClass.READ
                if read_only
                else EffectClass.WRITE
            )
            clauses = tuple(
                CapabilityClause(
                    stage=None,
                    batch_id=None,
                    step_id=None,
                    target_id=target_id,
                    effect_class=effect,
                    normalized_pattern=tool_name,
                    path_scope=(),
                    timeout_seconds=timeout_seconds,
                )
                for target_id in (target_ids or (None,))
            )
            service_ids = ()
            inventory_snapshot_id = None

        paths = tuple(dict.fromkeys(path for clause in clauses for path in clause.path_scope))
        resources = [ResourceRef(ResourceKind.ENVIRONMENT, environment_id)]
        resources.extend(ResourceRef(ResourceKind.HOST, item) for item in target_ids)
        resources.extend(ResourceRef(ResourceKind.SERVICE, item) for item in service_ids)
        resources.extend(ResourceRef(ResourceKind.PATH, item) for item in paths)
        parsed = protocol in {
            CapabilityProtocol.SHELL_ARGV,
            CapabilityProtocol.CONTROLLED_SHELL,
        }
        return PermissionRequest(
            actor_id=actor_id,
            environment_id=environment_id,
            protocol=protocol,
            resources=tuple(resources),
            target_ids=target_ids,
            clauses=clauses,
            risk=risk,
            target_count=len(target_ids),
            concurrency_safe=concurrency_safe,
            tool_name=tool_name,
            tool_schema_hash=tool_schema_hash,
            tool_binding_hash=tool_binding_hash,
            parser_id=self._parser.parser_id if parsed else None,
            parser_version=self._parser.version if parsed else None,
            policy_version=self._policy_version,
            executor_version=self.executor_version,
            service_ids=service_ids,
            inventory_snapshot_id=inventory_snapshot_id,
            workspace_root=workspace_root,
            local_execution=local_execution,
        )

    def _readonly_clauses(self, value: BaseModel) -> tuple[CapabilityClause, ...]:
        commands = getattr(value, "commands", None)
        if not isinstance(commands, tuple) or not commands:
            raise CapabilityAnalysisError(
                "invalid_protocol_input", "Shell argv input does not contain commands"
            )
        clauses = []
        for command in commands:
            argv = getattr(command, "argv", None)
            if not isinstance(argv, tuple):
                raise CapabilityAnalysisError(
                    "invalid_protocol_input", "Shell argv command is invalid"
                )
            self._analyze_readonly_argv(argv)
            try:
                parsed = self._parser.parse(shlex.join(argv), ShellDialect.BASH)
            except CommandParseError as exc:
                raise CapabilityAnalysisError(exc.code, exc.safe_message) from exc
            target_ids = getattr(command, "target_ids", None)
            if not isinstance(target_ids, tuple) or not target_ids:
                raise CapabilityAnalysisError(
                    "invalid_protocol_input", "Shell argv targets are invalid"
                )
            timeout = float(getattr(command, "timeout_seconds", 0))
            purpose = getattr(command, "purpose", None)
            command_id = getattr(command, "command_id", None)
            for target_id in target_ids:
                for pattern in parsed.permission_patterns:
                    clauses.append(
                        CapabilityClause(
                            stage=None,
                            batch_id=None,
                            step_id=str(command_id) if command_id else None,
                            target_id=target_id,
                            effect_class=EffectClass.READ,
                            normalized_pattern=pattern,
                            path_scope=parsed.path_scope,
                            timeout_seconds=timeout,
                            model_declared_purpose=(purpose if isinstance(purpose, str) else None),
                        )
                    )
        return tuple(clauses)

    def _controlled_clauses(
        self, value: BaseModel, target_ids: tuple[str, ...]
    ) -> tuple[tuple[CapabilityClause, ...], tuple[str, ...], str]:
        batches = getattr(value, "batches", None)
        if not isinstance(batches, tuple) or not batches:
            raise CapabilityAnalysisError(
                "invalid_protocol_input", "Controlled Shell input does not contain batches"
            )
        if self._inventory is None:
            raise CapabilityAnalysisError(
                "inventory_required", "Controlled Shell requires trusted inventory"
            )
        service_id = getattr(value, "service_id", None)
        if not isinstance(service_id, str) or not service_id:
            raise CapabilityAnalysisError(
                "invalid_protocol_input", "Controlled Shell service is invalid"
            )
        try:
            self._inventory.validate_service_targets(service_id, target_ids)
        except (KeyError, ValueError) as exc:
            raise CapabilityAnalysisError(
                "service_target_mismatch",
                "Controlled Shell targets do not belong to the requested service",
            ) from exc

        clauses = []
        working_directories = {
            self._inventory.host(target_id).working_directory for target_id in target_ids
        }
        if len(working_directories) != 1:
            raise CapabilityAnalysisError(
                "working_directory_mismatch",
                "Controlled Shell targets do not share one frozen working directory",
            )
        cwd = working_directories.pop()
        for batch in batches:
            batch_id = str(getattr(batch, "batch_id", ""))
            for step in getattr(batch, "write_steps", ()):
                command = getattr(step, "command", None)
                text = getattr(command, "canonical_text", None)
                if not isinstance(text, str):
                    raise CapabilityAnalysisError(
                        "invalid_protocol_input", "Controlled Shell step is invalid"
                    )
                try:
                    parsed = self._parser.parse(text, ShellDialect.BASH)
                except CommandParseError as exc:
                    raise CapabilityAnalysisError(
                        getattr(exc, "code", "unsupported_shell_dialect"),
                        getattr(exc, "safe_message", "Shell dialect is not supported"),
                    ) from exc
                for pattern in parsed.permission_patterns:
                    clauses.append(
                        CapabilityClause(
                            stage=PlanStage.WRITE,
                            batch_id=batch_id,
                            step_id=str(getattr(step, "step_id", "")),
                            target_id=str(getattr(step, "target_id", "")),
                            effect_class=EffectClass.WRITE,
                            normalized_pattern=pattern,
                            path_scope=tuple(dict.fromkeys((*parsed.path_scope, cwd))),
                            timeout_seconds=float(getattr(step, "timeout_seconds", 0)),
                            working_directory=cwd,
                            model_declared_purpose=str(getattr(step, "purpose", "")),
                        )
                    )
            for step in getattr(batch, "verification_steps", ()):
                if getattr(step, "kind", None) == "step_result":
                    continue
                argv = getattr(step, "argv", None)
                if not isinstance(argv, tuple):
                    raise CapabilityAnalysisError(
                        "invalid_protocol_input", "Verification argv is invalid"
                    )
                try:
                    self._analyze_readonly_argv(argv)
                    parsed = self._parser.parse(shlex.join(argv), ShellDialect.BASH)
                except (CapabilityAnalysisError, CommandParseError) as exc:
                    raise CapabilityAnalysisError(
                        "verification_command_not_allowed",
                        "Verification command is not allowed",
                    ) from exc
                for pattern in parsed.permission_patterns:
                    clauses.append(
                        CapabilityClause(
                            stage=PlanStage.VERIFICATION,
                            batch_id=batch_id,
                            step_id=str(getattr(step, "step_id", "")),
                            target_id=str(getattr(step, "target_id", "")),
                            effect_class=EffectClass.READ,
                            normalized_pattern=pattern,
                            path_scope=parsed.path_scope,
                            timeout_seconds=float(getattr(step, "timeout_seconds", 0)),
                            model_declared_purpose=str(getattr(step, "purpose", "")),
                        )
                    )
        return tuple(clauses), (service_id,), self._inventory.snapshot_id

    @staticmethod
    def _analyze_readonly_argv(argv: tuple[str, ...]) -> None:
        def deny(message: str) -> None:
            raise CapabilityAnalysisError("command_not_allowed", message)

        if not argv or len(argv) > 32 or any(not item or len(item) > 2048 for item in argv):
            deny("Command argv must be non-empty and bounded")
        if any(_SHELL_META.search(item) for item in argv) or any(
            item in _SHELL_OPERATORS for item in argv
        ):
            deny("Shell control syntax is forbidden")
        executable = argv[0]
        if not _EXECUTABLE_PATTERN.fullmatch(executable):
            deny("Command executable is not an allowed binary form")
        executable_name = PurePosixPath(executable).name.lower()
        if executable_name in _BLOCKED_EXECUTABLES and executable_name != "curl":
            deny("Command executable is blocked")
        if executable_name == "curl":
            _validate_loopback_curl(argv, deny)
        pattern_options = _PROGRAM_PATTERN_OPTIONS.get(executable_name, frozenset())
        for index, argument in enumerate(argv[1:], start=1):
            path_like = argument.startswith(("/", "./", "../"))
            program_pattern = argv[index - 1].lower() in pattern_options
            if path_like and _PATH_GLOB.search(argument) and not program_pattern:
                raise CapabilityAnalysisError(
                    "unexpanded_path_glob",
                    "Pathname glob syntax is not expanded in direct argv; use concrete paths "
                    "or a read-only program's explicit pattern option",
                )
        lowered = tuple(item.lower() for item in argv[1:])
        if executable_name == "find" and any(
            item in {"-delete", "-exec", "-execdir", "-ok", "-okdir"}
            for item in lowered
        ):
            deny("Find mutation and execution actions are forbidden")
        if executable_name == "sysctl" and (
            "-w" in lowered or any("=" in item for item in lowered)
        ):
            deny("Sysctl writes are forbidden")
        if executable_name == "ip" and any(
            item in {"add", "append", "change", "delete", "del", "flush", "replace", "set"}
            for item in lowered
        ):
            deny("Network configuration changes are forbidden")
        if any(_SENSITIVE_PATH.search(item) for item in argv[1:]):
            deny("Protected paths are forbidden")


def _validate_loopback_curl(
    argv: tuple[str, ...], deny: Callable[[str], NoReturn]
) -> None:
    urls: list[str] = []
    index = 1
    while index < len(argv):
        argument = argv[index]
        if argument in _CURL_FLAG_OPTIONS:
            index += 1
            continue
        if argument in _CURL_TIMEOUT_OPTIONS:
            if index + 1 >= len(argv):
                deny("Curl timeout option requires a value")
            try:
                timeout = float(argv[index + 1])
            except ValueError:
                deny("Curl timeout must be numeric")
            if not 0 < timeout <= 30:
                deny("Curl timeout exceeds the read-only limit")
            index += 2
            continue
        if argument in _CURL_OUTPUT_OPTIONS:
            if index + 1 >= len(argv) or argv[index + 1] not in {"-", "/dev/null"}:
                deny("Curl output is limited to stdout or /dev/null")
            index += 2
            continue
        if argument in _CURL_WRITE_OUT_OPTIONS:
            if index + 1 >= len(argv) or argv[index + 1] != "%{http_code}":
                deny("Curl write-out is limited to the HTTP status code")
            index += 2
            continue
        if argument.startswith(("http://", "https://")):
            urls.append(argument)
            index += 1
            continue
        deny("Curl option is not allowed for read-only health checks")

    if len(urls) != 1:
        deny("Curl health checks require exactly one URL")
    parsed = urlsplit(urls[0])
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        deny("Curl is limited to unauthenticated loopback HTTP reads")
    try:
        port = parsed.port
    except ValueError:
        deny("Curl URL port is invalid")
    if port is not None and not 1 <= port <= 65535:
        deny("Curl URL port is invalid")
