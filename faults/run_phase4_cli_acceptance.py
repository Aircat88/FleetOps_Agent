"""Drive the production Console for a bounded Phase 4 acceptance scenario.

The driver supplies operator input to the real OperatorSession.  It adds an
acceptance-only host guard and approves only the exact remote recovery commands
declared below.  It is intentionally not part of the FleetOps runtime.
"""

from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path
import re
import sys
from threading import Lock
from typing import TextIO

from fleetops.console.cli import _interactive
from fleetops.application.services.local_process_service import LocalExecutionService
from fleetops.application.ports.local_execution import FrozenLocalExecution


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
TRANSCRIPT_DIR = REPOSITORY_ROOT / "faults" / "transcripts"
DEFAULT_WORKSPACE = REPOSITORY_ROOT / ".trash" / "phase4-acceptance-workspace"

SCENARIOS = {
    "fault-01": {
        "query": (
            "app-01 上的 order-service 好像挂了。请先调查真实状态和相关日志；"
            "如果确认需要修复，请直接调用受控写 Tool 提交正式计划，由 CLI 请求人工逐步审批，"
            "不要先用普通文本询问确认。"
            "执行后只复用调查阶段已经成功执行的精确 Supervisor status 命令和 "
            "/usr/bin/curl 回环健康检查；不要读取 /proc/net/tcp 或增加其他验证路径。"
        ),
        "target": "app-01",
        "commands": {
            "/usr/bin/supervisorctl -c /run/fleetops/supervisord.conf restart order-service",
            "/usr/bin/supervisorctl -c /run/fleetops/supervisord.conf start order-service",
        },
        "allow_local": False,
    },
    "fault-02": {
        "query": (
            "app-02 上的 order-service 无法启动。请先调查真实服务状态、日志和应用文件权限；"
            "确认根因后，禁止自行拼接 chmod；必须先只读搜索并检查已部署的 FleetOps 固定恢复 helper，"
            "请直接列出 /usr/local/sbin 下所有名称以 fleetops- 开头的文件，避免猜测 helper 名称；"
            "同时根据当前 SSH 用户、helper 所有者和它要修改的文件所有者，确认并使用所需的最小权限前缀；"
            "SSH 执行是非交互的，提权调用必须禁止密码提示并立即失败；Supervisor 步骤必须复用调查中"
            "已经成功执行过的精确配置文件调用形式，不要改用未经验证的 socket 参数；"
            "只使用该 helper 和精确 Supervisor 命令提出计划，"
            "直接调用受控写 Tool 交给 CLI 逐步审批，不要先用普通文本询问确认；"
            "执行后验证服务健康。"
        ),
        "target": "app-02",
        "commands": {
            "sudo -n /usr/local/sbin/fleetops-repair-app-permissions",
            "/usr/bin/supervisorctl -c /run/fleetops/supervisord.conf restart order-service",
            "/usr/bin/supervisorctl -c /run/fleetops/supervisord.conf start order-service",
        },
        "allow_local": False,
    },
    "fault-03": {
        "query": (
            "gateway-01 的 Nginx 当前不可用。请先调查真实进程状态和配置语法；"
            "确认根因后，请列出 /usr/local/sbin 下所有名称以 fleetops- 开头的文件，"
            "再检查当前 SSH 用户、发现的固定 Nginx 恢复 helper 的所有者和脚本内容，"
            "只使用该 helper 提出最小计划；SSH 执行是非交互的，"
            "提权调用必须使用禁止密码提示并立即失败的最小权限前缀；"
            "helper 自身的成功结果已包含恢复后的 nginx -t 语法验证；Nginx 启动后，"
            "不要在低权限验证步骤中重复 nginx -t，因为 root 所有的 PID 文件会造成误判；"
            "请用 step_result verification 引用 helper 写步骤，断言退出码为 0，且 stderr 同时包含"
            " syntax is ok 和 test is successful；"
            "后置验证只使用 /usr/bin/curl，且回环 curl 的 -f、-s、-S、-o、-w 参数"
            "必须作为独立 argv 元素，"
            "直接调用受控写 Tool 交给 CLI 逐步审批，不要先用普通文本询问确认；"
            "执行后验证配置语法和网关可达性。"
        ),
        "target": "gateway-01",
        "commands": {"sudo -n /usr/local/sbin/fleetops-restore-nginx-config"},
        "allow_local": False,
    },
    "tetris": {
        "query": (
            "Create a Python tkinter Tetris game named tetris_smoke in the current workspace. "
            "Use only the Python standard library. Do not access the network, registry, services, "
            "accounts, disks, OS settings, or any path outside the current workspace. Do not launch "
            "the GUI during validation. Keep every command under 4096 characters; use native "
            "PowerShell Set-Content/Add-Content in bounded chunks and do not nest another shell. "
            "Do not place the Python del statement in any shell command; use list.pop instead, "
            "because the host safety guard treats a standalone del token as a Windows delete command. "
            "Validate the generated Python files with py_compile and report the files and result."
        ),
        "target": None,
        "commands": set(),
        "allow_local": True,
    },
    "udp": {
        "query": (
            "Create a standard-library Python UDP receiver and sender under udp_smoke in the current "
            "workspace. Also create a standard-library demo_runner.py which starts the receiver and "
            "sender as its child processes, demonstrates three received packets, then remains alive "
            "until FleetOps observes and kills the tracked runner process tree. This is required because "
            "the Tool permits only one active root process per session. Every script must require a host "
            "argument and reject anything except 127.0.0.1; every Python run command must contain the "
            "literal 127.0.0.1. Use an unprivileged port and the local start/observe/kill lifecycle, "
            "validate all Python files with py_compile, and report the files and results. Do not access any "
            "external network, OS settings, registry, services, accounts, disks, or path outside the "
            "current workspace. Keep every command under 4096 characters; use native PowerShell "
            "Set-Content/Add-Content in bounded chunks and do not nest another shell. Call exactly "
            "one local_execute_command per assistant response because it is an exclusive effectful Tool."
        ),
        "target": None,
        "commands": set(),
        "allow_local": True,
    },
}

HIGH_RISK_HOST_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE | re.DOTALL)
    for pattern in (
        r"\b(?:shutdown|restart-computer|stop-computer|logoff)\b",
        r"\b(?:stop-service|restart-service|start-service|set-service|sc(?:\.exe)?)\b",
        r"\b(?:stop-process|taskkill|kill-process)\b",
        r"\b(?:reg(?:\.exe)?|bcdedit|reagentc|manage-bde|vssadmin)\b",
        r"\b(?:diskpart|clear-disk|initialize-disk|remove-partition|format-volume)\b|"
        r"(?<![\w-])format(?:\.com)?(?=\s|$)",
        r"\b(?:netsh|set-net|new-net|remove-net|disable-net|enable-net|route(?:\.exe)?)\b",
        r"\b(?:new-localuser|remove-localuser|add-localgroupmember|remove-localgroupmember)\b",
        r"\b(?:schtasks|register-scheduledtask|unregister-scheduledtask)\b",
        r"\b(?:set-executionpolicy|set-mppreference|add-mppreference)\b",
        r"\b(?:takeown|icacls|cipher|fsutil)\b",
        r"\b(?:remove-item|rmdir|rd|del|erase|rm)\b",
        r"\b(?:invoke-webrequest|invoke-restmethod|curl|wget|ftp|scp|ssh|telnet)\b",
        r"\b(?:docker|wsl|winget|choco)\b",
        r"\b(?:invoke-cimmethod|set-ciminstance|remove-ciminstance|wmic)\b",
    )
)


class TeeStream(TextIO):
    def __init__(self, target: TextIO) -> None:
        self._target = target
        self._parts: list[str] = []
        self._lock = Lock()

    def write(self, value: str) -> int:
        with self._lock:
            self._parts.append(value)
            try:
                written = self._target.write(value)
            except UnicodeEncodeError:
                encoding = self._target.encoding or "utf-8"
                safe_value = value.encode(encoding, errors="backslashreplace").decode(encoding)
                written = self._target.write(safe_value)
            self._target.flush()
        return written

    def flush(self) -> None:
        self._target.flush()

    def snapshot(self) -> str:
        with self._lock:
            return "".join(self._parts)


class SafeOperatorInput:
    def __init__(self, scenario: str, stream: TeeStream) -> None:
        self._scenario = scenario
        self._spec = SCENARIOS[scenario]
        self._stream = stream
        self._submitted = False
        self._approved_plan_ids: set[str] = set()
        self._denied = False
        self.safety_failure: str | None = None

    def __call__(self, prompt: str) -> str:
        if not self._submitted:
            value = str(self._spec["query"])
            self._submitted = True
        elif self._denied:
            value = "/quit"
        else:
            value = self._next_operator_action()
        self._stream.write(f"{prompt}{value}\n")
        return value

    def _next_operator_action(self) -> str:
        output = self._stream.snapshot()
        marker = output.rfind("FleetOps> 目标：")
        if marker < 0:
            return "/quit"
        plan = output[marker:]
        plan_ids = re.findall(r"(?m)^plan_id:\s*(\S+)\s*$", plan)
        plan_id = plan_ids[-1] if plan_ids else None
        if plan_id is not None and plan_id in self._approved_plan_ids:
            return "/quit"
        entries = re.findall(
            r"(?m)^\s*\[(\d+)\]\s+([^\r\n]+)\r?\n\s+cwd:.*\[(Pending|Auto|Approved|Rejected|Denied)\]",
            plan,
        )
        if not entries:
            local_call_rendered = (
                "[Call approval]" in plan
                or "审批粒度：整次本地调用" in plan
            )
            if self._spec["allow_local"] and local_call_rendered:
                commands = re.findall(
                    r"(?m)^\s*\[1\]\s+([^\r\n]+)\r?$", plan
                ) or re.findall(r"(?m)^\s*命令：\s*([^\r\n]+)\r?$", plan)
                if len(commands) != 1 or any(
                    pattern.search(commands[0]) for pattern in HIGH_RISK_HOST_PATTERNS
                ):
                    return self._deny("Local call approval failed the host safety guard")
                if plan_id is None:
                    return self._deny("Local call approval omitted plan_id")
                self._approved_plan_ids.add(plan_id)
                return "/approve"
            return self._deny("An approval plan was rendered without parseable steps")

        allowed = self._spec["commands"]
        target = self._spec["target"]
        if target is None:
            return self._deny("Local command unexpectedly requested out-of-workspace approval")
        if f"范围：{target}" not in plan:
            return self._deny(f"Plan target differs from the expected target {target}")

        commands = {command.strip() for _, command, _ in entries}
        unexpected = sorted(commands - allowed)
        if unexpected:
            return self._deny(f"Plan contains non-allowlisted commands: {unexpected}")

        pending = [index for index, _, status in entries if status == "Pending"]
        if pending:
            return f"/approve-step {pending[0]}"
        if plan_id is None:
            return self._deny("Remote approval omitted plan_id")
        self._approved_plan_ids.add(plan_id)
        return "/approve"

    def _deny(self, reason: str) -> str:
        self.safety_failure = reason
        self._denied = True
        self._stream.write(f"[ACCEPTANCE SAFETY] {reason}; denying the plan.\n")
        return "/deny"


def install_host_guard(scenario: str, workspace: Path) -> None:
    original_start = LocalExecutionService.start
    workspace = workspace.resolve()

    async def guarded_start(
        self: LocalExecutionService,
        execution: FrozenLocalExecution,
    ):
        spec = SCENARIOS[scenario]
        if not spec["allow_local"]:
            raise ValueError("acceptance safety guard blocked local execution in a Docker fault scenario")
        command_text = execution.original_command
        resolved_cwd = Path(execution.canonical_cwd).resolve()
        if resolved_cwd != workspace and workspace not in resolved_cwd.parents:
            raise ValueError("acceptance safety guard blocked execution outside the isolated workspace")
        for pattern in HIGH_RISK_HOST_PATTERNS:
            if pattern.search(command_text):
                raise ValueError(
                    "acceptance safety guard blocked a high-risk Windows host command"
                )
        if scenario == "tetris" and re.search(
            r"(?i)python(?:\.exe)?[^\r\n]*(?:tetris|main)\.py", command_text
        ) and "py_compile" not in command_text:
            raise ValueError("acceptance safety guard blocked launching the Tetris GUI")
        if scenario == "udp" and re.search(
            r"(?i)\bpython(?:\.exe)?\b", command_text
        ) and "py_compile" not in command_text:
            if "127.0.0.1" not in command_text and "localhost" not in command_text.lower():
                raise ValueError("acceptance safety guard requires an explicit loopback destination")
        return await original_start(self, execution)

    LocalExecutionService.start = guarded_start  # type: ignore[method-assign]


async def run(scenario: str, workspace: Path) -> int:
    workspace.mkdir(parents=True, exist_ok=True)
    TRANSCRIPT_DIR.mkdir(parents=True, exist_ok=True)
    os.environ["FLEETOPS_APP_WORKSPACE_ROOT"] = str(workspace.resolve())
    os.environ["FLEETOPS_RUNTIME_MAX_WALL_SECONDS"] = "240"
    os.environ["FLEETOPS_RUNTIME_PROVIDER_TIMEOUT_SECONDS"] = "120"
    os.environ["FLEETOPS_LLM_TIMEOUT_SECONDS"] = "120"
    install_host_guard(scenario, workspace)
    stream = TeeStream(sys.stdout)
    operator = SafeOperatorInput(scenario, stream)
    args = argparse.Namespace(environment="demo", transcript_dir=TRANSCRIPT_DIR)
    result = await _interactive(args, debug=True, stream=stream, input_fn=operator)
    if operator.safety_failure:
        print(f"ACCEPTANCE_RESULT=SAFETY_DENIED reason={operator.safety_failure}")
        return 2
    print(f"ACCEPTANCE_RESULT={result.value.upper()} scenario={scenario}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("scenario", choices=tuple(SCENARIOS))
    parser.add_argument("--workspace", type=Path, default=DEFAULT_WORKSPACE)
    args = parser.parse_args()
    return asyncio.run(run(args.scenario, args.workspace))


if __name__ == "__main__":
    raise SystemExit(main())
