"""Pure renderers for Console state and typed domain views."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from typing import Any

from prompt_toolkit.utils import get_cwidth

from fleetops.agents.fleetops.plan import TaskPlan
from fleetops.application.services.action_plan_service import (
    ActionPlan,
    ApprovalRequest,
    LocalCallApprovalSubject,
    RemoteActionPlanSubject,
    ToolCallApprovalSubject,
)
from fleetops.console.theme import width_policy
from fleetops.console.view_model import (
    ActiveEntry,
    ConsoleViewState,
    DecisionKind,
    ScrollbackEntry,
    ScrollbackEntryKind,
)


FLEET_LOGO = r""" _____ _     _____ _____ _____
|  ___| |   | ____| ____|_   _|
| |_  | |   |  _| |  _|   | |
|  _| | |___| |___| |___  | |
|_|   |_____|_____|_____| |_|"""
COMPACT_LOGO = "FLEETOPS"


def render_welcome(
    *,
    workspace: str,
    model: str,
    environment: str,
    mode: str,
    width: int = 100,
    height: int = 24,
    debug: bool = False,
    recent_sessions: Sequence[Any] = (),
) -> str:
    policy = width_policy(width)
    if height < 16:
        commands = (" /help       Commands", " /sessions   Resume a Session")
    else:
        commands = (
            " /help       Commands and shortcuts",
            " /sessions   Resume a previous session",
            " /workspace  View or change workspace",
            " /mode       View or change execution mode",
        )
    if policy.compact_logo:
        metadata = f"{Path(workspace).name or workspace} | {model} | {environment}"
        lines = [COMPACT_LOGO, _truncate(metadata, width), "", *commands[:2]]
    else:
        lines = [
            FLEET_LOGO,
            "",
            "FleetOps Agent Console",
            workspace,
            "",
            f"Model        {model}",
            f"Environment  {environment}",
            f"Mode         {_mode_label(mode)}",
        ]
        recent = tuple(recent_sessions)[:3]
        if recent:
            lines.append("")
            for item in recent:
                sid = str(getattr(item, "session_id", ""))
                phase = str(getattr(item, "phase", ""))
                updated = getattr(item, "updated_at", "")
                ws = Path(str(getattr(item, "workspace_root", "") or "")).name
                lines.append(_truncate(f" {sid[:12]}  {phase}  {updated}  {ws}", width))
            lines.append(" /resume <id>  Continue a Session")
        lines.extend(("", *commands))
    lines.extend(("", "Ask a question or describe a task."))
    if debug:
        lines.extend(("", "DEBUG ENABLED"))
    return _fit_lines(lines, width)


def render_exit(
    *,
    session_id: str | None,
    status: str,
    environment: str,
    transcript_path: str | None,
    discarded: int = 0,
) -> str:
    lines = [COMPACT_LOGO]
    if discarded:
        lines.append(f"Discarded {discarded} queued prompt(s)")
    if session_id:
        lines.extend(
            (
                f"Session    {session_id}",
                f"Status     {status}",
                f"Continue   fleetops-console --environment {environment} --resume {session_id}",
            )
        )
    if transcript_path:
        lines.append(f"Transcript {transcript_path}")
    return "\n".join(lines)


def render_entry(entry: ScrollbackEntry, *, width: int = 100) -> str:
    if entry.entry_id == "console-welcome":
        return _bounded(entry.content, width=width)
    if entry.kind is ScrollbackEntryKind.USER:
        return _indent_body("YOU", entry.content)
    if entry.kind is ScrollbackEntryKind.ASSISTANT:
        return _indent_body(
            "FLEET", render_markdown_plain(entry.content, width=width - 2)
        )
    if entry.kind is ScrollbackEntryKind.TOOL:
        content = _bounded(entry.content, width=width)
        status = str(entry.details.get("status", "completed"))
        mark = "✓" if status in {"completed", "success", "partial"} else "×"
        title = tool_display_name(entry.title or "Tool")
        suffix = f"  {content}" if content else ""
        return _truncate(f"{mark} {title}{suffix}", width)
    if entry.kind is ScrollbackEntryKind.SUMMARY:
        return _truncate(f"▣ {entry.content}", width)
    if entry.kind is ScrollbackEntryKind.WARNING:
        return _indent_body("WARNING", _bounded(entry.content, width=width))
    if entry.kind is ScrollbackEntryKind.ERROR:
        return _indent_body("ERROR", _bounded(entry.content, width=width))
    return _indent_body(
        entry.title or "SYSTEM", _bounded(entry.content, width=width)
    )


def render_active(active: ActiveEntry, *, width: int = 100) -> str:
    if active.kind == "assistant":
        return (
            _indent_body("FLEET", render_markdown_plain(active.content, width=width - 2))
            if active.content else "THINKING"
        )
    return _truncate(
        f"TOOL  {tool_running_text(active.tool_name or 'Tool', active.activity)}",
        width,
    )


def render_task_plan(plan: TaskPlan, *, width: int = 100, details: bool = False) -> str:
    lines = [
        "PLAN REVIEW",
        f"Goal       {plan.goal}",
        f"Workspace  {plan.workspace_root}",
        f"Scope      {', '.join(plan.machine_scope) or 'local workspace'}",
        "",
    ]
    for index, step in enumerate(plan.steps, 1):
        lines.append(f"  {index}. [ ] {step.title}")
        if step.files:
            lines.append(f"     Files: {', '.join(step.files)}")
        if step.machine_ids:
            lines.append(f"     Machines: {', '.join(step.machine_ids)}")
        if step.effect_class != "unknown":
            approval = " · approval required" if step.requires_effect_approval else ""
            lines.append(f"     Effect: {step.effect_class}{approval}")
        if step.known_command:
            lines.append(f"     Command: {step.known_command}")
        lines.append(f"     Verify: {step.verification}")
        lines.append("")
    if details:
        lines.extend((
            f"Plan ID    {plan.plan_id}", f"Revision   {plan.revision}",
            f"Hash       {plan.content_hash}", "",
        ))
    lines.append("Choose: [Approve]  [Discuss]  [Reject]")
    return _fit_lines(lines, width)


def render_action_plan(
    plan: ActionPlan,
    subject: Any | None = None,
    *,
    width: int = 100,
    details: bool = False,
) -> str:
    current = subject or plan.subject
    value = plan.validated_arguments
    effect = str(value.get("expected_impact") or plan.tool_name)
    lines = ["PERMISSION REQUIRED", f"Effect      {effect}"]
    if plan.target_ids:
        lines.append(f"Targets     {', '.join(plan.target_ids)}")
    if isinstance(current, LocalCallApprovalSubject):
        execution = current.execution
        effects = ", ".join(sorted(item.value for item in execution.analysis.effects))
        lines.extend((
            "", f"  Command  {execution.original_command}",
            f"  Cwd      {execution.canonical_cwd}", f"  Effects  {effects}",
        ))
    elif isinstance(current, ToolCallApprovalSubject):
        lines.extend(("", f"  Tool     {current.tool_name}", "  Scope    one exact validated call"))
    elif isinstance(current, RemoteActionPlanSubject):
        approvals = {item.step_id: item.approval.value for item in current.step_approvals}
        index = 0
        for batch in value.get("batches", []):
            for step in batch.get("write_steps", []):
                index += 1
                sid = str(step.get("step_id", index))
                canonical = _canonical_command(step.get("command", {}))
                status = approvals.get(sid, "pending").title()
                lines.extend(("", f"  {index}. [{status}] {canonical}"))
                if step.get("target_id"):
                    lines.append(f"     Target: {step['target_id']}")
                if step.get("timeout_seconds") is not None:
                    lines.append(f"     Timeout: {step['timeout_seconds']}s")
            for verification in batch.get("verification_steps", []):
                command = " ".join(str(item) for item in verification.get("argv", []))
                if command:
                    lines.append(f"     Verification: {command}")
    lines.extend(("", "Risk: governed effect; exact approval is single-use"))
    if details:
        lines.extend((f"Plan ID    {plan.plan_id}", f"Hash       {plan.action_plan_hash}"))
    lines.append("Choose: [Approve once]  [Reject]")
    return _fit_lines(lines, width)


def render_question(question: str, *, width: int = 100) -> str:
    return _fit_lines(("INPUT REQUIRED", question, "", "Type your answer to continue."), width)


def render_error(
    message: str,
    *,
    code: str | None = None,
    completed: str = "none",
    next_action: str = "Review the details and retry.",
    width: int = 100,
) -> str:
    lines = [
        "ERROR", f"What happened  {message}", f"Completed      {completed}",
        f"Next action    {next_action}",
    ]
    if code:
        lines.append(f"Details        {code}")
    return _fit_lines(lines, width)


def render_turn_summary(
    *, agent: str, model: str, duration_seconds: float | None,
    input_tokens: int | None, output_tokens: int | None, tools: int,
    status: str = "completed", files_changed: int = 0,
) -> str:
    duration = f"{duration_seconds:.1f}s" if duration_seconds is not None else "duration unknown"
    usage = (
        f"{input_tokens:,} in / {output_tokens:,} out"
        if input_tokens is not None and output_tokens is not None else "usage unknown"
    )
    if status != "completed":
        duration = f"{status} after {duration}"
    parts = [agent, model, duration, usage, f"{tools} tools"]
    if files_changed:
        parts.append(f"{files_changed} files changed")
    return "▣ " + " · ".join(parts)


def render_state_plain(state: ConsoleViewState, *, width: int = 100) -> str:
    sections = [render_entry(entry, width=width) for entry in state.scrollback]
    if state.active is not None:
        sections.append(render_active(state.active, width=width))
    if state.decision is not None:
        if state.decision.kind is DecisionKind.TASK_PLAN:
            sections.append(render_task_plan(state.decision.value, width=width))
        elif state.decision.kind is DecisionKind.ACTION_PLAN:
            request: ApprovalRequest = state.decision.value
            sections.append(render_action_plan(request.plan, request.subject, width=width))
        elif state.decision.kind is DecisionKind.USER_INPUT:
            sections.append(render_question(str(state.decision.value), width=width))
        else:
            sections.append("CLOSE SESSION\nChoose: [Close]  [Cancel]")
    if state.notice is not None:
        sections.append(state.notice.message)
    return "\n\n".join(item for item in sections if item)


def render_markdown_plain(value: str, *, width: int = 100) -> str:
    try:
        from rich.console import Console
        from rich.markdown import Markdown
    except ImportError:
        return value
    stream = StringIO()
    console = Console(
        file=stream, width=max(20, width), force_terminal=False, color_system=None,
    )
    console.print(Markdown(value))
    return stream.getvalue().rstrip()


@dataclass(frozen=True, slots=True)
class ToolRenderRule:
    names: tuple[str, ...]
    verb: str
    running: str


TOOL_RENDER_RULES = (
    ToolRenderRule(("read_workspace_file", "workspace_read_file"), "Read", "Reading"),
    ToolRenderRule(("create_workspace_file", "workspace_create_file"), "Created", "Creating"),
    ToolRenderRule(("edit_workspace_file", "apply_patch"), "Modified", "Editing"),
    ToolRenderRule(("search_workspace", "workspace_search"), "Searched", "Searching"),
    ToolRenderRule(("execute_local_command", "local_command"), "Ran", "Running"),
    ToolRenderRule(("linux_read_file",), "Read", "Reading"),
    ToolRenderRule(("linux_execute_controlled_commands",), "Ran remotely", "Running remotely"),
)


def tool_display_name(name: str) -> str:
    for rule in TOOL_RENDER_RULES:
        if name in rule.names:
            return rule.verb
    return name.replace("_", " ").title()


def tool_running_text(name: str, target: str = "") -> str:
    for rule in TOOL_RENDER_RULES:
        if name in rule.names:
            return f"{rule.running} {target}...".replace("  ", " ")
    return f"Running {tool_display_name(name)}..."


def _mode_label(mode: str) -> str:
    return "approval required" if mode == "approval_required" else mode.replace("_", " ")


def _indent_body(title: str, content: str) -> str:
    body = "\n".join(f"  {line}" if line else "" for line in content.splitlines())
    return f"{title}\n{body}" if body else title


def _fit_lines(lines: Sequence[str], width: int) -> str:
    result = []
    for value in lines:
        parts = str(value).splitlines() or [""]
        result.extend(_truncate(line, width) for line in parts)
    return "\n".join(result)


def _truncate(value: str, width: int) -> str:
    if width <= 1:
        return "" if width <= 0 else value[:1]
    if get_cwidth(value) <= width:
        return value
    result = []
    used = 0
    for character in value:
        character_width = max(0, get_cwidth(character))
        if used + character_width > width - 1:
            break
        result.append(character)
        used += character_width
    return "".join(result) + "…"


def _bounded(value: str, *, width: int, max_lines: int = 200, max_chars: int = 32 * 1024) -> str:
    truncated = len(value) > max_chars
    lines = value[:max_chars].splitlines()
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        truncated = True
    result = "\n".join(_truncate(line, width) for line in lines)
    if truncated:
        result += "\n… output truncated; use /details <entry-id>"
    return result


def _canonical_command(value: Mapping[str, Any]) -> str:
    executable = str(value.get("executable", ""))
    argv = value.get("argv", ())
    return " ".join((executable, *(str(item) for item in argv))).strip() or "controlled command"
