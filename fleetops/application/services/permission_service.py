"""Build normalized permission requests and apply the default FleetOps policy."""

from __future__ import annotations
from typing import TYPE_CHECKING, Callable, NoReturn

from pathlib import PurePosixPath
from dataclasses import dataclass
from fnmatch import fnmatchcase
import re
import shlex
from urllib.parse import urlsplit

from pydantic import BaseModel

from fleetops.application.ports.command_parser import CommandParseError, CommandParser, ShellDialect
from fleetops.application.ports.local_execution import (
    AnalysisCompleteness,
    LocalCommandParserPort,
    LocalEffect,
    LocalExecutionAction,
    LocalExecutionSettingsSnapshot,
)
from fleetops.application.ports.policy import (
    CapabilityClause,
    CapabilityProtocol,
    EffectClass,
    PlanStage,
    PermissionRequest,
    PolicyDecision,
    PolicyDisposition,
    ResourceKind,
    ResourceRef,
)
from fleetops.application.services.inventory_service import InventoryService
from fleetops.application.services.local_execution import normalize_local_execution
from fleetops.application.services.workspace_guard import (
    evaluate_normalized_local_permission,
)

if TYPE_CHECKING:
    from fleetops.application.services.deny_patterns import DenyPatternMatcher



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
    "find": frozenset(
        {"-name", "-iname", "-path", "-ipath", "-regex", "-iregex"}
    ),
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
    """Translate protocol-shaped inputs into one policy request without Tool-name branches."""

    executor_version = "fleetops-tool-executor-v4"

    def __init__(
        self,
        parser: CommandParser,
        *,
        policy_version: str,
        inventory: InventoryService | None = None,
        local_command_parser: LocalCommandParserPort | None = None,
        local_execution_settings: LocalExecutionSettingsSnapshot | None = None,
    ) -> None:
        self._parser = parser
        self._policy_version = policy_version
        self._inventory = inventory
        self._local_command_parser = local_command_parser
        self._local_execution_settings = local_execution_settings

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
        elif protocol is CapabilityProtocol.LOCAL_SHELL:
            command_text = str(getattr(validated_input, "command_text", ""))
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
                    working_directory=getattr(validated_input, "working_directory", None),
                    shell_dialect=str(
                        getattr(validated_input, "shell_dialect", "powershell")
                    ),
                    process_id=process_id,
                    workspace_root=workspace_root,
                    session_id=session_id,
                    source_run_id=source_run_id or "unknown-run",
                    source_call_id=source_call_id or "unknown-call",
                    retention_scope=str(
                        getattr(validated_input, "retention_scope", "run")
                    ),
                    settings=self._local_execution_settings,
                    parser=self._local_command_parser,
                    policy_version=self._policy_version,
                    executor_version=self.executor_version,
                )
            except (TypeError, ValueError) as exc:
                raise CapabilityAnalysisError(
                    "invalid_local_execution", str(exc)
                ) from exc
            clauses = tuple(
                CapabilityClause(
                    stage=None,
                    batch_id=None,
                    step_id=None,
                    target_id=target_id,
                    effect_class=(
                        EffectClass.READ if action == "observe" else EffectClass.WRITE
                    ),
                    normalized_pattern=(
                        local_execution.original_command
                        or f"local_process:{local_execution.action.value}"
                    ),
                    path_scope=(
                        (
                            local_execution.canonical_cwd,
                            *(
                                item.resolved_path
                                for item in local_execution.analysis.path_references
                            ),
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
            service_ids: tuple[str, ...] = ()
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

        paths = tuple(
            dict.fromkeys(path for clause in clauses for path in clause.path_scope)
        )
        resources = [ResourceRef(ResourceKind.ENVIRONMENT, environment_id)]
        resources.extend(ResourceRef(ResourceKind.HOST, item) for item in target_ids)
        resources.extend(ResourceRef(ResourceKind.SERVICE, item) for item in service_ids)
        resources.extend(ResourceRef(ResourceKind.PATH, item) for item in paths)
        parsed = protocol in {
            CapabilityProtocol.SHELL_ARGV,
            CapabilityProtocol.CONTROLLED_SHELL,
        }
        parser_id = self._parser.parser_id if parsed else None
        parser_version = self._parser.version if parsed else None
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
            parser_id=parser_id,
            parser_version=parser_version,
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
                            model_declared_purpose=(
                                purpose if isinstance(purpose, str) else None
                            ),
                        )
                    )
        return tuple(clauses)

    def _controlled_clauses(
        self,
        value: BaseModel,
        target_ids: tuple[str, ...],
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
        cwd = self._inventory.inventory.ssh.working_directory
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
                            path_scope=tuple(
                                dict.fromkeys((*parsed.path_scope, cwd))
                            ),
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
        if any(_SHELL_META.search(item) for item in argv) or any(item in _SHELL_OPERATORS for item in argv):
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
        if executable_name == "find" and any(item in {"-delete", "-exec", "-execdir", "-ok", "-okdir"} for item in lowered):
            deny("Find mutation and execution actions are forbidden")
        if executable_name == "sysctl" and ("-w" in lowered or any("=" in item for item in lowered)):
            deny("Sysctl writes are forbidden")
        if executable_name == "ip" and any(item in {"add", "append", "change", "delete", "del", "flush", "replace", "set"} for item in lowered):
            deny("Network configuration changes are forbidden")
        if any(_SENSITIVE_PATH.search(item) for item in argv[1:]):
            deny("Protected paths are forbidden")


def _validate_loopback_curl(
    argv: tuple[str, ...], deny: Callable[[str], NoReturn]
) -> None:
    """Allow bounded HTTP health reads without enabling external network access."""

    reject = deny  # Keep the nested error factory used by the argv analyzer.
    urls: list[str] = []
    index = 1
    while index < len(argv):
        argument = argv[index]
        if argument in _CURL_FLAG_OPTIONS:
            index += 1
            continue
        if argument in _CURL_TIMEOUT_OPTIONS:
            if index + 1 >= len(argv):
                reject("Curl timeout option requires a value")
            try:
                timeout = float(argv[index + 1])
            except ValueError:
                reject("Curl timeout must be numeric")
            if not 0 < timeout <= 30:
                reject("Curl timeout exceeds the read-only limit")
            index += 2
            continue
        if argument in _CURL_OUTPUT_OPTIONS:
            if index + 1 >= len(argv) or argv[index + 1] not in {"-", "/dev/null"}:
                reject("Curl output is limited to stdout or /dev/null")
            index += 2
            continue
        if argument in _CURL_WRITE_OUT_OPTIONS:
            if index + 1 >= len(argv) or argv[index + 1] != "%{http_code}":
                reject("Curl write-out is limited to the HTTP status code")
            index += 2
            continue
        if argument.startswith(("http://", "https://")):
            urls.append(argument)
            index += 1
            continue
        reject("Curl option is not allowed for read-only health checks")

    if len(urls) != 1:
        reject("Curl health checks require exactly one URL")
    parsed = urlsplit(urls[0])
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        reject("Curl is limited to unauthenticated loopback HTTP reads")
    try:
        port = parsed.port
    except ValueError:
        reject("Curl URL port is invalid")
    if port is not None and not 1 <= port <= 65535:
        reject("Curl URL port is invalid")


class FleetOpsPolicy:
    def __init__(
        self,
        environment_id: str,
        *,
        environment_kind: str | None = None,
        version: str = "fleetops-command-policy-v4",
        allowed_actor_ids: frozenset[str] | None = None,
        rules: tuple[CommandPolicyRule, ...] = (),
        deny_matcher: "DenyPatternMatcher | None" = None,
        local_deny_matcher: "DenyPatternMatcher | None" = None,
    ) -> None:
        self._environment_id = environment_id
        self._environment_kind = (
            environment_kind
            if environment_kind is not None
            else ("production" if environment_id.lower().startswith("prod") else "test")
        )
        self.version = version
        self._allowed_actor_ids = allowed_actor_ids
        self._rules = rules
        self._deny_matcher = deny_matcher
        self._local_deny_matcher = local_deny_matcher

    async def evaluate(self, request: PermissionRequest) -> PolicyDecision:
        if request.environment_id != self._environment_id:
            return self._deny("environment_denied", "Environment is not allowed")
        if self._allowed_actor_ids is not None and request.actor_id not in self._allowed_actor_ids:
            return self._deny("actor_denied", "Actor is not allowed")
        if any(clause.effect_class is EffectClass.UNKNOWN for clause in request.clauses):
            return self._deny("unknown_effect", "Command effect could not be determined")
        # Deny pattern check for remote shell commands
        if self._deny_matcher is not None and request.protocol.value in ("controlled_shell", "shell_argv"):
            for clause in request.clauses:
                denied = self._deny_matcher.check(clause.normalized_pattern)
                if denied is not None:
                    return self._deny(
                        "dangerous_command_blocked",
                        f"Dangerous command blocked: {denied[1]}",
                        clause,
                    )
        if request.protocol is CapabilityProtocol.LOCAL_SHELL:
            return self._evaluate_local(request)

        write_clauses = tuple(
            clause for clause in request.clauses
            if clause.effect_class is EffectClass.WRITE
        )
        if not write_clauses:
            if request.protocol is CapabilityProtocol.CONTROLLED_SHELL:
                return self._deny(
                    "write_command_not_allowed",
                    "Controlled Shell requires at least one write clause",
                )
            return PolicyDecision(
                PolicyDisposition.ALLOW,
                "governed_read",
                "Normalized read-only capability is allowed",
            )

        if request.protocol is not CapabilityProtocol.CONTROLLED_SHELL:
            return self._deny("write_disabled", "Write capabilities are disabled")
        if self._environment_kind != "test":
            return self._deny("production_write_denied", "Production writes are denied")
        if any(
            clause.stage is not PlanStage.VERIFICATION
            for clause in request.clauses
            if clause.effect_class is EffectClass.READ
        ):
            return self._deny(
                "verification_command_not_allowed",
                "Controlled-plan reads must be frozen verification steps",
            )

        candidates = tuple(
            rule for rule in self._rules if rule.matches_envelope(request)
        )
        if not candidates:
            same_capability = tuple(
                rule for rule in self._rules
                if rule.matches_capability(request)
            )
            if not same_capability:
                return self._deny("write_disabled", "Write capabilities are disabled")
            same_service = tuple(
                rule for rule in same_capability if rule.matches_service(request)
            )
            if not same_service:
                return self._deny(
                    "service_target_mismatch",
                    "Controlled Shell service does not match an allowed capability",
                )
            return self._deny("target_not_allowed", "Target set is not allowed")

        matched_ids = []
        for clause in write_clauses:
            matches = tuple(
                rule for rule in candidates if rule.matches_clause(clause)
            )
            denied = self._select(matches, PolicyDisposition.DENY)
            if denied is not None:
                return PolicyDecision(
                    PolicyDisposition.DENY,
                    denied.rule_id,
                    denied.safe_reason,
                    (denied.rule_id,),
                    clause.stage,
                    clause.batch_id,
                    clause.step_id,
                    clause.target_id,
                )
            approval = self._select(matches, PolicyDisposition.REQUIRE_APPROVAL)
            if approval is None:
                return self._deny_clause(clause, candidates)
            matched_ids.append(approval.rule_id)
        return PolicyDecision(
            PolicyDisposition.REQUIRE_APPROVAL,
            "controlled_plan_requires_approval",
            "Exact controlled plan requires approval",
            tuple(dict.fromkeys(matched_ids)),
        )

    def _evaluate_local(self, request: PermissionRequest) -> PolicyDecision:
        if self._environment_kind != "test":
            return self._deny("production_write_denied", "Production writes are denied")
        clause = request.clauses[0]
        execution = request.local_execution
        if execution is None:
            return self._deny(
                "local_execution_not_normalized",
                "Local execution did not cross the normalization boundary",
            )
        if execution.action is LocalExecutionAction.OBSERVE:
            return PolicyDecision(
                PolicyDisposition.ALLOW,
                "owned_process_observation",
                "Observation of a session-owned process is allowed",
            )
        if execution.action is LocalExecutionAction.KILL:
            return PolicyDecision(
                PolicyDisposition.ALLOW,
                "owned_process_termination",
                "Termination of a session-owned process is allowed",
            )
        if self._local_deny_matcher is not None:
            denied = self._local_deny_matcher.check(execution.original_command)
            if denied is not None:
                return self._deny(
                    "dangerous_command_blocked",
                    f"Dangerous command blocked: {denied[1]}",
                )
        if not request.workspace_root or not execution.canonical_cwd:
            return self._deny(
                "workspace_required", "Local command execution requires a workspace"
            )
        disposition = evaluate_normalized_local_permission(
            execution, request.workspace_root
        )
        if disposition == "require_approval":
            return PolicyDecision(
                PolicyDisposition.REQUIRE_APPROVAL,
                "workspace_boundary_requires_approval",
                "Local command may write outside the workspace",
                ("workspace_boundary",),
            )
        if execution.analysis.completeness is AnalysisCompleteness.INCOMPLETE:
            return PolicyDecision(
                PolicyDisposition.REQUIRE_APPROVAL,
                "local_analysis_incomplete",
                "Local command could not be analyzed completely",
                tuple(
                    f"local_analysis:{item}"
                    for item in execution.analysis.reason_codes
                ) or ("local_analysis:unknown",),
            )
        allowed_effects = {
            LocalEffect.WORKSPACE_READ,
            LocalEffect.WORKSPACE_WRITE,
            LocalEffect.DEPENDENCY_CHANGE,
        }
        disallowed = execution.analysis.effects - allowed_effects
        if disallowed:
            names = tuple(sorted(item.value for item in disallowed))
            return PolicyDecision(
                PolicyDisposition.REQUIRE_APPROVAL,
                "local_effects_require_approval",
                "Local command has an environment-level effect",
                tuple(f"local_effect:{item}" for item in names),
            )
        return PolicyDecision(
            PolicyDisposition.ALLOW,
            "local_workspace_effects_allowed",
            "Local command has a recognized workspace-confined effect",
        )

    @staticmethod
    def _select(
        rules: tuple[CommandPolicyRule, ...], disposition: PolicyDisposition
    ) -> CommandPolicyRule | None:
        selected = tuple(rule for rule in rules if rule.disposition is disposition)
        if not selected:
            return None
        return sorted(selected, key=lambda item: (-item.priority, item.rule_id))[0]

    @classmethod
    def _deny_clause(
        cls,
        clause: CapabilityClause,
        candidates: tuple[CommandPolicyRule, ...],
    ) -> PolicyDecision:
        if not any(rule.matches_target(clause) for rule in candidates):
            return cls._deny("target_not_allowed", "Target is not allowed", clause)
        target_rules = tuple(rule for rule in candidates if rule.matches_target(clause))
        if not any(rule.matches_timeout(clause) for rule in target_rules):
            return cls._deny(
                "timeout_exceeded", "Step timeout exceeds the allowed limit", clause
            )
        timeout_rules = tuple(
            rule for rule in target_rules if rule.matches_timeout(clause)
        )
        if not any(rule.matches_paths(clause) for rule in timeout_rules):
            return cls._deny(
                "path_not_allowed", "Step path scope is not allowed", clause
            )
        return cls._deny(
            "write_command_not_allowed", "Write command is not allowed", clause
        )

    @staticmethod
    def _deny(
        code: str,
        reason: str,
        clause: CapabilityClause | None = None,
    ) -> PolicyDecision:
        return PolicyDecision(
            PolicyDisposition.DENY,
            code,
            reason,
            stage=clause.stage if clause else None,
            batch_id=clause.batch_id if clause else None,
            step_id=clause.step_id if clause else None,
            target_id=clause.target_id if clause else None,
        )


@dataclass(frozen=True, slots=True)
class CommandPolicyRule:
    """Declarative normalized-command rule; DENY always wins across matches."""

    rule_id: str
    disposition: PolicyDisposition
    safe_reason: str
    environments: frozenset[str] = frozenset()
    actor_ids: frozenset[str] = frozenset()
    protocols: frozenset[CapabilityProtocol] = frozenset()
    target_ids: frozenset[str] = frozenset()
    service_ids: frozenset[str] = frozenset()
    path_prefixes: tuple[str, ...] = ()
    command_patterns: tuple[str, ...] = ()
    effects: frozenset[EffectClass] = frozenset()
    max_target_count: int | None = None
    max_timeout_seconds: float | None = None
    priority: int = 0

    def __post_init__(self) -> None:
        if not self.rule_id or not self.safe_reason:
            raise ValueError("policy rule identity and reason must not be blank")
        if self.max_target_count is not None and self.max_target_count <= 0:
            raise ValueError("policy rule max target count must be positive")
        if self.max_timeout_seconds is not None and self.max_timeout_seconds <= 0:
            raise ValueError("policy rule max timeout must be positive")

    def matches_capability(self, request: PermissionRequest) -> bool:
        if self.environments and request.environment_id not in self.environments:
            return False
        if self.actor_ids and request.actor_id not in self.actor_ids:
            return False
        if self.protocols and request.protocol not in self.protocols:
            return False
        return True

    def matches_envelope(self, request: PermissionRequest) -> bool:
        if not self.matches_capability(request):
            return False
        if not self.matches_service(request):
            return False
        if not self.matches_target_count(request):
            return False
        return True

    def matches_service(self, request: PermissionRequest) -> bool:
        if self.service_ids and not set(request.service_ids) <= self.service_ids:
            return False
        if self.service_ids and not request.service_ids:
            return False
        return True

    def matches_target_count(self, request: PermissionRequest) -> bool:
        if self.max_target_count is not None and request.target_count > self.max_target_count:
            return False
        return True

    def matches_target(self, clause: CapabilityClause) -> bool:
        return not self.target_ids or clause.target_id in self.target_ids

    def matches_timeout(self, clause: CapabilityClause) -> bool:
        return (
            self.max_timeout_seconds is None
            or clause.timeout_seconds <= self.max_timeout_seconds
        )

    def matches_paths(self, clause: CapabilityClause) -> bool:
        if not self.path_prefixes:
            return True
        return all(
            any(
                path == prefix or path.startswith(prefix.rstrip("/") + "/")
                for prefix in self.path_prefixes
            )
            for path in clause.path_scope
        )

    def matches_clause(self, clause: CapabilityClause) -> bool:
        if self.effects and clause.effect_class not in self.effects:
            return False
        if not self.matches_target(clause) or not self.matches_timeout(clause):
            return False
        if not self.matches_paths(clause):
            return False
        if self.command_patterns and not any(
            fnmatchcase(clause.normalized_pattern, rule_pattern)
            for rule_pattern in self.command_patterns
        ):
            return False
        return True
