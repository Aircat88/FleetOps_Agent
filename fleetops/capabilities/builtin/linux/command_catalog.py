"""Fixed Linux command templates; no model-facing arbitrary shell."""

from __future__ import annotations

import re

from fleetops.application.ports.remote_access import RemoteCommand


_SYSTEMD_UNIT = re.compile(r"^[a-zA-Z0-9@_.-]{1,128}\.service$")


def load_average() -> RemoteCommand:
    return RemoteCommand("linux.load_average", ("cat", "/proc/loadavg"))


def memory_info() -> RemoteCommand:
    return RemoteCommand("linux.memory_info", ("cat", "/proc/meminfo"))


def root_disk() -> RemoteCommand:
    return RemoteCommand("linux.root_disk", ("df", "-Pk", "/"))


def uptime() -> RemoteCommand:
    return RemoteCommand("linux.uptime", ("cat", "/proc/uptime"))


def process_status(pattern: str) -> RemoteCommand:
    if not pattern or len(pattern) > 256:
        raise ValueError("invalid managed process pattern")
    return RemoteCommand("linux.process_status", ("pgrep", "-fa", pattern))


def recent_logs(path: str, lines: int) -> RemoteCommand:
    _validate_absolute_path(path)
    if not 1 <= lines <= 500:
        raise ValueError("log line count is outside the allowed range")
    return RemoteCommand("linux.recent_logs", ("tail", "-n", str(lines), path))


def local_port(port: int) -> RemoteCommand:
    _validate_port(port)
    return RemoteCommand(
        "linux.local_port", ("nc", "-z", "-w", "2", "127.0.0.1", str(port))
    )


def connectivity(address: str, port: int) -> RemoteCommand:
    if not address or len(address) > 253:
        raise ValueError("invalid inventory network address")
    _validate_port(port)
    return RemoteCommand(
        "linux.connectivity", ("nc", "-z", "-w", "2", address, str(port))
    )


def config_content(path: str) -> RemoteCommand:
    _validate_absolute_path(path)
    return RemoteCommand("linux.config_content", ("cat", "--", path))


def systemd_status(unit: str) -> RemoteCommand:
    """Contract-tested renderer for real Linux hosts outside the Docker demo."""
    if not _SYSTEMD_UNIT.fullmatch(unit):
        raise ValueError("invalid systemd unit")
    return RemoteCommand(
        "linux.systemd_status",
        (
            "systemctl",
            "show",
            "--no-pager",
            "--property=ActiveState,SubState,Result,ExecMainStatus",
            "--",
            unit,
        ),
    )


def _validate_port(port: int) -> None:
    if not 1 <= port <= 65535:
        raise ValueError("invalid port")


def _validate_absolute_path(path: str) -> None:
    if not path.startswith("/") or "\x00" in path or "\n" in path:
        raise ValueError("invalid managed path")
