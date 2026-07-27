"""Build normalized permission requests and apply the default FleetOps policy."""

from __future__ import annotations

from pathlib import PurePosixPath
from dataclasses import dataclass
from fnmatch import fnmatchcase
import re
import shlex

from pydantic import BaseModel

from fleetops.application.ports.command_parser import CommandParseError, CommandParser, ShellDialect
from fleetops.application.ports.policy import (
    CapabilityProtocol,
    EffectClass,
    PermissionRequest,
    PolicyDecision,
    PolicyDisposition,
    ResourceKind,
    ResourceRef,
)
from fleetops.application.services.inventory_service import InventoryService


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


class CapabilityAnalysisError(ValueError):
    def __init__(self, code: str, safe_message: str) -> None:
        self.code = code
        self.safe_message = safe_message
        super().__init__(safe_message)


class FleetOpsPermissionRequestFactory:
    """Translate protocol-shaped inputs into one policy request without Tool-name branches."""

    executor_version = "fleetops-tool-executor-v3"

    def __init__(
        self,
        parser: CommandParser,
        *,
        policy_version: str,
        inventory: InventoryService | None = None,
    ) -> None:
        self._parser = parser
        self._policy_version = policy_version
        self._inventory = inventory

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
    ) -> PermissionRequest:
        parsed_commands = ()
        patterns = ()
        paths = ()
        working_directories = ()
        service_ids = ()
        inventory_snapshot_id = None
        requested_timeout = timeout_seconds
        purpose = None
        if protocol is CapabilityProtocol.SHELL_ARGV:
            parsed_commands, purpose = self._analyze_argv_plan(validated_input)
            patterns = tuple(
                pattern
                for command in parsed_commands
                for pattern in command.permission_patterns
            )
            paths = tuple(
                dict.fromkeys(path for command in parsed_commands for path in command.path_scope)
            )
        elif protocol is CapabilityProtocol.CONTROLLED_SHELL:
            (
                parsed_commands,
                purpose,
                working_directories,
                service_ids,
                inventory_snapshot_id,
                requested_timeout,
            ) = self._analyze_shell_plan(validated_input, target_ids, timeout_seconds)
            patterns = tuple(
                pattern
                for command in parsed_commands
                for pattern in command.permission_patterns
            )
            paths = tuple(
                dict.fromkeys(path for command in parsed_commands for path in command.path_scope)
            )
            paths = tuple(dict.fromkeys((*paths, *working_directories)))

        effect = EffectClass.READ if read_only else EffectClass.WRITE
        if protocol is CapabilityProtocol.INTERNAL:
            effect = EffectClass.NONE if read_only else EffectClass.WRITE
        resources = [ResourceRef(ResourceKind.ENVIRONMENT, environment_id)]
        resources.extend(ResourceRef(ResourceKind.HOST, item) for item in target_ids)
        resources.extend(ResourceRef(ResourceKind.SERVICE, item) for item in service_ids)
        resources.extend(ResourceRef(ResourceKind.PATH, item) for item in paths)
        parser_id = self._parser.parser_id if parsed_commands else None
        parser_version = self._parser.version if parsed_commands else None
        return PermissionRequest(
            actor_id=actor_id,
            environment_id=environment_id,
            protocol=protocol,
            resources=tuple(resources),
            target_ids=target_ids,
            normalized_patterns=patterns,
            parsed_commands=parsed_commands,
            working_directory=None,
            path_scope=paths,
            network_scope=(),
            effect_class=effect,
            risk=risk,
            timeout_seconds=requested_timeout,
            target_count=len(target_ids),
            concurrency_safe=concurrency_safe,
            tool_name=tool_name,
            tool_schema_hash=tool_schema_hash,
            parser_id=parser_id,
            parser_version=parser_version,
            policy_version=self._policy_version,
            executor_version=self.executor_version,
            model_declared_purpose=purpose,
            service_ids=service_ids,
            working_directories=working_directories,
            inventory_snapshot_id=inventory_snapshot_id,
        )

    def _analyze_argv_plan(self, value: BaseModel):
        commands = getattr(value, "commands", None)
        if not isinstance(commands, tuple) or not commands:
            raise CapabilityAnalysisError(
                "invalid_protocol_input", "Shell argv input does not contain commands"
            )
        parsed = []
        purposes = []
        for command in commands:
            argv = getattr(command, "argv", None)
            if not isinstance(argv, tuple):
                raise CapabilityAnalysisError(
                    "invalid_protocol_input", "Shell argv command is invalid"
                )
            self._analyze_readonly_argv(argv)
            try:
                parsed.append(self._parser.parse(shlex.join(argv), ShellDialect.BASH))
            except CommandParseError as exc:
                raise CapabilityAnalysisError(exc.code, exc.safe_message) from exc
            purpose = getattr(command, "purpose", None)
            if isinstance(purpose, str):
                purposes.append(purpose)
        return tuple(parsed), "; ".join(purposes) or None

    def _analyze_shell_plan(
        self,
        value: BaseModel,
        target_ids: tuple[str, ...],
        default_timeout: float,
    ):
        batches = getattr(value, "batches", None)
        if isinstance(batches, tuple) and batches:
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
            parsed = []
            purposes = []
            working_directories = []
            timeouts = []
            for batch in batches:
                for step in getattr(batch, "write_steps", ()):
                    text = getattr(step, "command_text", None)
                    dialect = getattr(step, "shell_dialect", ShellDialect.BASH)
                    cwd = getattr(step, "working_directory", None)
                    if not isinstance(text, str) or not isinstance(cwd, str):
                        raise CapabilityAnalysisError(
                            "invalid_protocol_input", "Controlled Shell step is invalid"
                        )
                    try:
                        parsed.append(self._parser.parse(text, ShellDialect(dialect)))
                    except (CommandParseError, ValueError) as exc:
                        raise CapabilityAnalysisError(
                            getattr(exc, "code", "unsupported_shell_dialect"),
                            getattr(exc, "safe_message", "Shell dialect is not supported"),
                        ) from exc
                    working_directories.append(cwd)
                    timeouts.append(float(getattr(step, "timeout_seconds", default_timeout)))
                    purposes.append(str(getattr(step, "purpose", "")))
                for step in getattr(batch, "verification_steps", ()):
                    argv = getattr(step, "argv", None)
                    if not isinstance(argv, tuple):
                        raise CapabilityAnalysisError(
                            "invalid_protocol_input", "Verification argv is invalid"
                        )
                    self._analyze_readonly_argv(argv)
                    try:
                        parsed.append(self._parser.parse(shlex.join(argv), ShellDialect.BASH))
                    except CommandParseError as exc:
                        raise CapabilityAnalysisError(exc.code, exc.safe_message) from exc
                    timeouts.append(float(getattr(step, "timeout_seconds", default_timeout)))
                    purposes.append(str(getattr(step, "purpose", "")))
            return (
                tuple(parsed),
                "; ".join(item for item in purposes if item) or None,
                tuple(dict.fromkeys(working_directories)),
                (service_id,),
                self._inventory.snapshot_id,
                max(timeouts, default=default_timeout),
            )

        commands = getattr(value, "commands", None)
        if not isinstance(commands, tuple) or not commands:
            raise CapabilityAnalysisError(
                "invalid_protocol_input", "Controlled Shell input does not contain commands"
            )
        parsed = []
        purposes = []
        for command in commands:
            text = getattr(command, "command_text", None)
            dialect = getattr(command, "shell_dialect", ShellDialect.BASH)
            if not isinstance(text, str):
                raise CapabilityAnalysisError(
                    "invalid_protocol_input", "Controlled Shell command text is invalid"
                )
            try:
                parsed.append(self._parser.parse(text, ShellDialect(dialect)))
            except (CommandParseError, ValueError) as exc:
                code = getattr(exc, "code", "unsupported_shell_dialect")
                message = getattr(exc, "safe_message", "Shell dialect is not supported")
                raise CapabilityAnalysisError(code, message) from exc
            purpose = getattr(command, "purpose", None)
            if isinstance(purpose, str):
                purposes.append(purpose)
        return (
            tuple(parsed),
            "; ".join(purposes) or None,
            (),
            (),
            self._inventory.snapshot_id if self._inventory else None,
            default_timeout,
        )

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
        if executable_name in _BLOCKED_EXECUTABLES:
            deny("Command executable is blocked")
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


class FleetOpsPolicy:
    def __init__(
        self,
        environment_id: str,
        *,
        environment_kind: str | None = None,
        version: str = "fleetops-command-policy-v2",
        allowed_actor_ids: frozenset[str] | None = None,
        rules: tuple[CommandPolicyRule, ...] = (),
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

    async def evaluate(self, request: PermissionRequest) -> PolicyDecision:
        if request.environment_id != self._environment_id:
            return self._deny("environment_denied", "Environment is not allowed")
        if self._allowed_actor_ids is not None and request.actor_id not in self._allowed_actor_ids:
            return self._deny("actor_denied", "Actor is not allowed")
        if request.effect_class is EffectClass.UNKNOWN:
            return self._deny("unknown_effect", "Command effect could not be determined")
        if request.effect_class is EffectClass.WRITE:
            if self._environment_kind != "test":
                return self._deny("production_write_denied", "Production writes are denied")
            matches = tuple(rule for rule in self._rules if rule.matches(request))
            for disposition in (
                PolicyDisposition.DENY,
                PolicyDisposition.REQUIRE_APPROVAL,
                PolicyDisposition.ALLOW,
            ):
                selected = tuple(
                    rule for rule in matches if rule.disposition is disposition
                )
                if selected:
                    rule = sorted(selected, key=lambda item: (-item.priority, item.rule_id))[0]
                    return PolicyDecision(disposition, rule.rule_id, rule.safe_reason)
            return self._deny("write_disabled", "Write capabilities are disabled")
        return PolicyDecision(
            PolicyDisposition.ALLOW,
            "governed_read",
            "Normalized read-only capability is allowed",
        )

    @staticmethod
    def _deny(code: str, reason: str) -> PolicyDecision:
        return PolicyDecision(PolicyDisposition.DENY, code, reason)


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

    def matches(self, request: PermissionRequest) -> bool:
        if self.environments and request.environment_id not in self.environments:
            return False
        if self.actor_ids and request.actor_id not in self.actor_ids:
            return False
        if self.protocols and request.protocol not in self.protocols:
            return False
        if self.effects and request.effect_class not in self.effects:
            return False
        if self.target_ids and not set(request.target_ids) <= self.target_ids:
            return False
        if self.service_ids and not set(request.service_ids) <= self.service_ids:
            return False
        if self.service_ids and not request.service_ids:
            return False
        if self.max_target_count is not None and request.target_count > self.max_target_count:
            return False
        if self.max_timeout_seconds is not None and request.timeout_seconds > self.max_timeout_seconds:
            return False
        if self.path_prefixes and any(
            not any(path == prefix or path.startswith(prefix.rstrip("/") + "/") for prefix in self.path_prefixes)
            for path in request.path_scope
        ):
            return False
        if self.command_patterns and any(
            not any(fnmatchcase(pattern, rule_pattern) for rule_pattern in self.command_patterns)
            for pattern in request.normalized_patterns
        ):
            return False
        return True
