"""Deterministic guardrails for model-generated read-only command argv."""

from __future__ import annotations

from pathlib import PurePosixPath
import re


_EXECUTABLE_PATTERN = re.compile(
    r"^(?:/(?:usr/)?(?:s?bin)/)?[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$"
)
_BLOCKED_EXECUTABLES = frozenset(
    {
        "apk",
        "apt",
        "apt-get",
        "ash",
        "awk",
        "bash",
        "busybox",
        "chattr",
        "chgrp",
        "chmod",
        "chown",
        "cp",
        "curl",
        "dash",
        "dd",
        "dnf",
        "docker",
        "env",
        "eval",
        "fdisk",
        "git",
        "halt",
        "install",
        "iptables",
        "kill",
        "killall",
        "kubectl",
        "ln",
        "login",
        "make",
        "mkfs",
        "mkdir",
        "mount",
        "mv",
        "nc",
        "netcat",
        "nft",
        "nice",
        "node",
        "nohup",
        "npm",
        "nsenter",
        "passwd",
        "perl",
        "pip",
        "pip3",
        "pkill",
        "poweroff",
        "python",
        "python3",
        "reboot",
        "rm",
        "rmdir",
        "rpm",
        "rsync",
        "ruby",
        "scp",
        "sed",
        "service",
        "sftp",
        "sh",
        "shutdown",
        "socat",
        "ssh",
        "su",
        "sudo",
        "systemctl",
        "tar",
        "tee",
        "telnet",
        "timeout",
        "touch",
        "truncate",
        "umount",
        "unshare",
        "useradd",
        "userdel",
        "usermod",
        "vi",
        "vim",
        "wget",
        "xargs",
        "yum",
        "zsh",
    }
)
_SHELL_META = re.compile(r"(?:\$\(|`|\n|\r|\x00)")
_SENSITIVE_PATH = re.compile(
    r"(?:^|/)(?:\.ssh|\.env|shadow|gshadow|sudoers)(?:$|/)|"
    r"^/(?:root|run/secrets|var/run/secrets)(?:$|/)|"
    r"^/proc/(?:self|\d+)/(?:environ|mem)(?:$|/)",
    re.IGNORECASE,
)
_SHELL_OPERATOR_ARGUMENTS = frozenset(
    {";", "&&", "||", "|", "&", ">", ">>", "<", "<<"}
)


def validate_readonly_argv(argv: tuple[str, ...]) -> tuple[str, ...]:
    """Reject obvious side-effect, escape, secret, and shell-control patterns.

    This is a second defensive layer behind the model-facing Tool description.
    It is deliberately conservative but is not a proof that an arbitrary binary
    is side-effect free; runtime isolation and least privilege remain mandatory.
    """

    if not argv:
        raise ValueError("command argv must not be empty")
    if len(argv) > 32:
        raise ValueError("command argv contains too many arguments")
    if any(not item or len(item) > 2048 for item in argv):
        raise ValueError("command arguments must be non-empty and bounded")
    if any(_SHELL_META.search(item) for item in argv):
        raise ValueError("command arguments contain shell control syntax")
    if any(item in _SHELL_OPERATOR_ARGUMENTS for item in argv):
        raise ValueError("shell operators are not accepted; use argv only")

    executable = argv[0]
    if not _EXECUTABLE_PATTERN.fullmatch(executable):
        raise ValueError("command executable must be a standard binary name or path")
    executable_name = PurePosixPath(executable).name.lower()
    if executable_name in _BLOCKED_EXECUTABLES:
        raise ValueError("command executable is blocked for read-only diagnostics")

    lowered = tuple(item.lower() for item in argv[1:])
    if executable_name == "find" and any(
        item in {"-delete", "-exec", "-execdir", "-ok", "-okdir"}
        for item in lowered
    ):
        raise ValueError("find mutation and execution actions are blocked")
    if executable_name == "sysctl" and (
        "-w" in lowered or any("=" in item for item in lowered)
    ):
        raise ValueError("sysctl writes are blocked")
    if executable_name == "ip" and any(
        item in {"add", "append", "change", "delete", "del", "flush", "replace", "set"}
        for item in lowered
    ):
        raise ValueError("network configuration changes are blocked")
    if any(_SENSITIVE_PATH.search(item) for item in argv[1:]):
        raise ValueError("command attempts to read a protected path")
    return argv

