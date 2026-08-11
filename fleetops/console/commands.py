"""Single source of truth for Console slash commands."""

from __future__ import annotations

from dataclasses import dataclass
from difflib import get_close_matches
from enum import StrEnum
from typing import Callable

from fleetops.console.view_model import ConsoleViewState, DecisionKind


class CommandAvailability(StrEnum):
    ALWAYS = "always"
    IDLE = "idle"
    SESSION = "session"
    QUEUE = "queue"
    TASK_PLAN = "task_plan"
    ACTION_PLAN = "action_plan"


CommandHandler = Callable[[str], object]


@dataclass(frozen=True, slots=True)
class CommandSpec:
    name: str
    aliases: tuple[str, ...]
    usage: str
    description: str
    availability: CommandAvailability
    handler: str


@dataclass(frozen=True, slots=True)
class ParsedCommand:
    spec: CommandSpec
    argument: str
    invoked_as: str


@dataclass(frozen=True, slots=True)
class CommandParseError:
    message: str


COMMAND_SPECS = (
    CommandSpec("help", (), "/help [command]", "Show commands and shortcuts", CommandAvailability.ALWAYS, "help"),
    CommandSpec("new", (), "/new", "Detach and start a blank Console", CommandAvailability.IDLE, "new"),
    CommandSpec("session", (), "/session", "Show the current Session", CommandAvailability.ALWAYS, "session"),
    CommandSpec("sessions", (), "/sessions", "List resumable Sessions", CommandAvailability.IDLE, "sessions"),
    CommandSpec("resume", (), "/resume <id>", "Resume a persistent Session", CommandAvailability.IDLE, "resume"),
    CommandSpec("history", (), "/history", "Show visible Session history", CommandAvailability.SESSION, "history"),
    CommandSpec("workspace", (), "/workspace [absolute-path]", "View or change workspace", CommandAvailability.IDLE, "workspace"),
    CommandSpec("mode", (), "/mode [default|full-auto]", "View or change execution mode", CommandAvailability.IDLE, "mode"),
    CommandSpec("machines", (), "/machines", "Show safe machine summaries", CommandAvailability.IDLE, "machines"),
    CommandSpec("scope", (), "/scope [ids|clear]", "View or replace machine scope", CommandAvailability.IDLE, "scope"),
    CommandSpec("queue", (), "/queue", "Show queued prompts", CommandAvailability.ALWAYS, "queue"),
    CommandSpec("drop", (), "/drop <n>", "Remove a queued prompt", CommandAvailability.QUEUE, "drop"),
    CommandSpec("edit", (), "/edit <n>", "Move a queued prompt into composer", CommandAvailability.QUEUE, "edit"),
    CommandSpec("cancel", (), "/cancel", "Cancel the active Run", CommandAvailability.ALWAYS, "cancel"),
    CommandSpec("approve-plan", (), "/approve-plan", "Approve the TaskPlan", CommandAvailability.TASK_PLAN, "approve_plan"),
    CommandSpec("discuss-plan", (), "/discuss-plan", "Return the TaskPlan for discussion", CommandAvailability.TASK_PLAN, "discuss_plan"),
    CommandSpec("reject-plan", (), "/reject-plan", "Reject the TaskPlan", CommandAvailability.TASK_PLAN, "reject_plan"),
    CommandSpec("approve-step", (), "/approve-step <n>", "Approve one ActionPlan step", CommandAvailability.ACTION_PLAN, "approve_step"),
    CommandSpec("reject-step", (), "/reject-step <n>", "Reject one ActionPlan step", CommandAvailability.ACTION_PLAN, "reject_step"),
    CommandSpec("approve", (), "/approve", "Approve once", CommandAvailability.ACTION_PLAN, "approve"),
    CommandSpec("deny", (), "/deny", "Reject the ActionPlan", CommandAvailability.ACTION_PLAN, "deny"),
    CommandSpec("storage", (), "/storage", "Show Session storage usage", CommandAvailability.SESSION, "storage"),
    CommandSpec("export", (), "/export <absolute-path>", "Export Session data", CommandAvailability.SESSION, "export"),
    CommandSpec("cleanup", (), "/cleanup", "Preview Session data cleanup", CommandAvailability.SESSION, "cleanup"),
    CommandSpec("cleanup-confirm", (), "/cleanup-confirm <session-id>", "Confirm Session data cleanup", CommandAvailability.SESSION, "cleanup_confirm"),
    CommandSpec("details", (), "/details [entry-id]", "Show technical details", CommandAvailability.ALWAYS, "details"),
    CommandSpec("close", (), "/close [cancel]", "Close this Session without exiting", CommandAvailability.SESSION, "close"),
    CommandSpec("quit", ("exit", "back"), "/quit", "Detach and exit; Session remains resumable", CommandAvailability.ALWAYS, "quit"),
)


class CommandRegistry:
    def __init__(self, specs: tuple[CommandSpec, ...] = COMMAND_SPECS) -> None:
        self.specs = specs
        self._names: dict[str, CommandSpec] = {}
        for spec in specs:
            for name in (spec.name, *spec.aliases):
                key = name.casefold()
                if key in self._names:
                    raise ValueError(f"duplicate command name: {name}")
                self._names[key] = spec

    def parse(self, value: str) -> ParsedCommand | CommandParseError | None:
        stripped = value.lstrip()
        if not stripped.startswith("/"):
            return None
        token, separator, argument = stripped[1:].partition(" ")
        if not token:
            return CommandParseError("Unknown command /. Use /help to list commands.")
        spec = self._names.get(token.casefold())
        if spec is None:
            choices = get_close_matches(token.casefold(), tuple(self._names), n=1, cutoff=0.5)
            suggestion = f" Did you mean /{choices[0]}?" if choices else " Use /help to list commands."
            return CommandParseError(f"Unknown command /{token}.{suggestion}")
        return ParsedCommand(spec, argument if separator else "", token)

    def available(self, spec: CommandSpec, state: ConsoleViewState) -> tuple[bool, str | None]:
        availability = spec.availability
        if availability is CommandAvailability.ALWAYS:
            return True, None
        if availability is CommandAvailability.IDLE:
            if state.active_run_id is not None:
                return False, "An active Run must finish or be cancelled first."
            if state.decision is not None:
                return False, "Resolve the current decision first."
            return True, None
        if availability is CommandAvailability.SESSION:
            return (True, None) if state.session.session_id else (False, "No Session is selected.")
        if availability is CommandAvailability.QUEUE:
            return (True, None) if state.queue else (False, "The queue is empty.")
        expected = DecisionKind.TASK_PLAN if availability is CommandAvailability.TASK_PLAN else DecisionKind.ACTION_PLAN
        if state.decision is None or state.decision.kind is not expected:
            return False, f"No {expected.value.replace('_', ' ')} decision is open."
        return True, None

    def completion_items(self, prefix: str = "") -> tuple[CommandSpec, ...]:
        normalized = prefix.lstrip("/").casefold()
        return tuple(
            spec for spec in self.specs
            if not normalized
            or spec.name.casefold().startswith(normalized)
            or any(alias.casefold().startswith(normalized) for alias in spec.aliases)
        )

    def help_text(self, command: str | None = None) -> str:
        if command:
            normalized = command.lstrip("/").casefold()
            spec = self._names.get(normalized)
            if spec is None:
                return f"Unknown command /{command.lstrip('/')}"
            aliases = f" (aliases: {', '.join('/' + item for item in spec.aliases)})" if spec.aliases else ""
            return f"{spec.usage}{aliases}\n  {spec.description}"
        return "\n".join(f"{spec.usage:<34} {spec.description}" for spec in self.specs)


DEFAULT_COMMAND_REGISTRY = CommandRegistry()
