"""Pure, deterministic state projection for the FleetOps Console."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal, TypeAlias


class ConsolePhase(StrEnum):
    READY = "ready"
    THINKING = "thinking"
    TOOL = "tool"
    WAITING = "waiting"
    CANCELLING = "cancelling"
    ERROR = "error"


class ScrollbackEntryKind(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"
    SYSTEM = "system"
    WARNING = "warning"
    ERROR = "error"
    PLAN = "plan"
    PERMISSION = "permission"
    SUMMARY = "summary"


class DecisionKind(StrEnum):
    TASK_PLAN = "task_plan"
    ACTION_PLAN = "action_plan"
    USER_INPUT = "user_input"
    CLOSE_CONFIRM = "close_confirm"


@dataclass(frozen=True, slots=True)
class SessionView:
    session_id: str | None = None
    revision: int | None = None
    environment: str = "demo"
    workspace: str = ""
    mode: str = "approval_required"
    model: str = "unknown"
    phase: str = "discussion"


@dataclass(frozen=True, slots=True)
class ScrollbackEntry:
    entry_id: str
    kind: ScrollbackEntryKind
    content: str
    run_id: str | None = None
    title: str | None = None
    details: dict[str, Any] = field(default_factory=dict)
    created_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ActiveEntry:
    key: str
    kind: Literal["assistant", "tool"]
    run_id: str
    content: str = ""
    block_id: str | None = None
    call_id: str | None = None
    tool_name: str | None = None
    activity: str = ""
    started_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class DecisionView:
    kind: DecisionKind
    value: Any
    selected: int = 0
    submitting: bool = False


@dataclass(frozen=True, slots=True)
class QueuedTurnView:
    queue_id: str
    text: str


@dataclass(frozen=True, slots=True)
class ComposerState:
    draft: str = ""
    cursor: int = 0
    history_index: int | None = None
    completion_menu: tuple[str, ...] = ()
    enabled: bool = True


@dataclass(frozen=True, slots=True)
class FooterState:
    phase: ConsolePhase = ConsolePhase.READY
    activity: str = ""
    queue_size: int = 0
    model: str = "unknown"
    mode: str = "approval_required"
    escape_hint: str | None = None


@dataclass(frozen=True, slots=True)
class NoticeView:
    message: str
    level: Literal["info", "warning", "error"] = "info"


@dataclass(frozen=True, slots=True)
class ConsoleViewState:
    phase: ConsolePhase = ConsolePhase.READY
    session: SessionView = field(default_factory=SessionView)
    scrollback: tuple[ScrollbackEntry, ...] = ()
    active: ActiveEntry | None = None
    decision: DecisionView | None = None
    queue: tuple[QueuedTurnView, ...] = ()
    composer: ComposerState = field(default_factory=ComposerState)
    footer: FooterState = field(default_factory=FooterState)
    notice: NoticeView | None = None
    active_run_id: str | None = None
    cancelling: bool = False
    error_active: bool = False
    terminal_keys: frozenset[str] = frozenset()
    diagnostics: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ConsoleStarted:
    environment: str
    workspace: str
    mode: str
    model: str


@dataclass(frozen=True, slots=True)
class SessionSelected:
    session_id: str
    revision: int
    environment: str
    workspace: str
    mode: str
    model: str
    phase: str = "discussion"


@dataclass(frozen=True, slots=True)
class SessionDetached:
    pass


@dataclass(frozen=True, slots=True)
class SessionClosed:
    pass


@dataclass(frozen=True, slots=True)
class UserPromptAccepted:
    entry_id: str
    content: str
    created_at: datetime | None = None
    run_id: str | None = None


@dataclass(frozen=True, slots=True)
class AssistantStarted:
    run_id: str
    block_id: str | None = None
    created_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class AssistantDelta:
    run_id: str
    block_id: str
    text: str


@dataclass(frozen=True, slots=True)
class AssistantCompleted:
    run_id: str
    content: str
    block_id: str | None = None
    entry_id: str | None = None
    created_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class AssistantFailed:
    run_id: str
    message: str
    code: str | None = None


@dataclass(frozen=True, slots=True)
class ToolPrepared:
    run_id: str
    call_id: str
    tool_name: str | None
    created_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ToolStarted:
    run_id: str
    tool_name: str
    call_id: str | None = None
    activity: str = ""
    created_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ToolCompleted:
    run_id: str
    tool_name: str
    call_id: str | None = None
    summary: str = ""
    status: str = "completed"
    details: dict[str, Any] = field(default_factory=dict)
    created_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ToolFailed:
    run_id: str
    tool_name: str
    call_id: str | None = None
    message: str = "Tool failed"
    details: dict[str, Any] = field(default_factory=dict)
    created_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ToolCancelled:
    run_id: str
    tool_name: str
    call_id: str | None = None
    message: str = "Tool cancelled"
    created_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class TaskPlanRequested:
    plan: Any


@dataclass(frozen=True, slots=True)
class TaskPlanDecided:
    decision: str


@dataclass(frozen=True, slots=True)
class ActionPlanRequested:
    approval_request: Any


@dataclass(frozen=True, slots=True)
class ActionPlanDecided:
    decision: str


@dataclass(frozen=True, slots=True)
class UserInputRequested:
    question: str


@dataclass(frozen=True, slots=True)
class UserInputAnswered:
    pass


@dataclass(frozen=True, slots=True)
class CloseConfirmRequested:
    session_id: str


@dataclass(frozen=True, slots=True)
class CloseConfirmDecided:
    close: bool


@dataclass(frozen=True, slots=True)
class QueueChanged:
    items: tuple[QueuedTurnView, ...]


@dataclass(frozen=True, slots=True)
class ComposerChanged:
    draft: str
    cursor: int | None = None


@dataclass(frozen=True, slots=True)
class CancelRequested:
    pass


@dataclass(frozen=True, slots=True)
class RunCancelled:
    run_id: str


@dataclass(frozen=True, slots=True)
class TurnCompleted:
    run_id: str
    status: str


@dataclass(frozen=True, slots=True)
class SummaryAdded:
    entry_id: str
    content: str
    run_id: str | None = None


@dataclass(frozen=True, slots=True)
class CommandSucceeded:
    message: str
    entry_id: str | None = None


@dataclass(frozen=True, slots=True)
class CommandFailed:
    message: str
    code: str | None = None


@dataclass(frozen=True, slots=True)
class NoticeChanged:
    message: str | None
    level: Literal["info", "warning", "error"] = "info"


@dataclass(frozen=True, slots=True)
class ReplayStarted:
    pass


@dataclass(frozen=True, slots=True)
class ReplayItem:
    entry: ScrollbackEntry


@dataclass(frozen=True, slots=True)
class ReplayCompleted:
    pass


UiAction: TypeAlias = (
    ConsoleStarted | SessionSelected | SessionDetached | SessionClosed
    | UserPromptAccepted | AssistantStarted | AssistantDelta | AssistantCompleted
    | AssistantFailed | ToolPrepared | ToolStarted | ToolCompleted | ToolFailed
    | ToolCancelled | TaskPlanRequested | TaskPlanDecided | ActionPlanRequested
    | ActionPlanDecided | UserInputRequested | UserInputAnswered
    | CloseConfirmRequested | CloseConfirmDecided | QueueChanged | ComposerChanged | CancelRequested
    | RunCancelled | TurnCompleted | SummaryAdded | CommandSucceeded | CommandFailed
    | NoticeChanged | ReplayStarted | ReplayItem | ReplayCompleted
)


class ConsoleUiReducer:
    """Reduce typed facts into an immutable Console view."""

    def __init__(self, state: ConsoleViewState | None = None) -> None:
        self._state = state or ConsoleViewState()

    @property
    def state(self) -> ConsoleViewState:
        return self._state

    def reduce(self, action: UiAction) -> ConsoleViewState:
        state = self._reduce(self._state, action)
        phase = _phase(state)
        self._state = replace(
            state,
            phase=phase,
            footer=replace(
                state.footer,
                phase=phase,
                activity=_activity(state),
                queue_size=len(state.queue),
                model=state.session.model,
                mode=state.session.mode,
            ),
            composer=replace(state.composer, enabled=state.decision is None),
        )
        return self._state

    @staticmethod
    def _reduce(state: ConsoleViewState, action: UiAction) -> ConsoleViewState:
        if isinstance(action, ConsoleStarted):
            return replace(state, session=replace(
                state.session, environment=action.environment,
                workspace=action.workspace, mode=action.mode, model=action.model,
            ))
        if isinstance(action, SessionSelected):
            return replace(state, session=SessionView(
                action.session_id, action.revision, action.environment,
                action.workspace, action.mode, action.model, action.phase,
            ), notice=None)
        if isinstance(action, (SessionDetached, SessionClosed)):
            return replace(
                state, session=replace(state.session, session_id=None, revision=None),
                scrollback=(), active=None, decision=None, active_run_id=None,
                cancelling=False, error_active=False, terminal_keys=frozenset(),
                composer=ComposerState(), notice=None,
            )
        if isinstance(action, UserPromptAccepted):
            return _append(state, ScrollbackEntry(
                action.entry_id, ScrollbackEntryKind.USER, action.content,
                run_id=action.run_id, created_at=action.created_at,
            ), clear_error=True)
        if isinstance(action, AssistantStarted):
            block = action.block_id or "pending"
            return replace(state, active=ActiveEntry(
                f"assistant:{action.run_id}:{block}", "assistant", action.run_id,
                block_id=action.block_id, activity="thinking",
                started_at=action.created_at,
            ), active_run_id=action.run_id, error_active=False)
        if isinstance(action, AssistantDelta):
            if not action.text:
                return state
            active = state.active
            if active is None or active.kind != "assistant":
                active = ActiveEntry(
                    f"assistant:{action.run_id}:{action.block_id}", "assistant",
                    action.run_id, block_id=action.block_id,
                )
            elif active.run_id != action.run_id or active.block_id not in (None, action.block_id):
                return replace(state, diagnostics=state.diagnostics + (
                    f"assistant delta key mismatch: {action.run_id}/{action.block_id}",
                ))
            return replace(state, active=replace(
                active, key=f"assistant:{action.run_id}:{action.block_id}",
                block_id=action.block_id, content=active.content + action.text,
                activity="responding",
            ), active_run_id=action.run_id)
        if isinstance(action, AssistantCompleted):
            key = f"assistant-terminal:{action.run_id}"
            if key in state.terminal_keys:
                return state
            active_text = state.active.content if (
                state.active and state.active.kind == "assistant"
                and state.active.run_id == action.run_id
            ) else ""
            result = _append(state, ScrollbackEntry(
                action.entry_id or key, ScrollbackEntryKind.ASSISTANT,
                action.content or active_text, run_id=action.run_id,
                created_at=action.created_at,
            ))
            return replace(
                result,
                active=None if not state.active or state.active.run_id == action.run_id else state.active,
                terminal_keys=result.terminal_keys | {key},
            )
        if isinstance(action, AssistantFailed):
            result = _append(state, ScrollbackEntry(
                f"assistant-error:{action.run_id}", ScrollbackEntryKind.ERROR,
                action.message, run_id=action.run_id, title="ERROR",
                details={"code": action.code} if action.code else {},
            ))
            return replace(result, active=None, active_run_id=None, error_active=True)
        if isinstance(action, ToolPrepared):
            return replace(state, active=ActiveEntry(
                f"tool:{action.run_id}:{action.call_id}", "tool", action.run_id,
                call_id=action.call_id, tool_name=action.tool_name,
                activity="preparing", started_at=action.created_at,
            ), active_run_id=action.run_id)
        if isinstance(action, ToolStarted):
            active = state.active
            call_id = action.call_id or (
                active.call_id if active and active.kind == "tool"
                and active.run_id == action.run_id else None
            )
            return replace(state, active=ActiveEntry(
                f"tool:{action.run_id}:{call_id or action.tool_name}", "tool",
                action.run_id, call_id=call_id, tool_name=action.tool_name,
                activity=action.activity or "running", started_at=action.created_at,
            ), active_run_id=action.run_id)
        if isinstance(action, (ToolCompleted, ToolFailed, ToolCancelled)):
            return _finish_tool(state, action)
        if isinstance(action, TaskPlanRequested):
            return replace(state, decision=DecisionView(DecisionKind.TASK_PLAN, action.plan))
        if isinstance(action, ActionPlanRequested):
            return replace(state, decision=DecisionView(DecisionKind.ACTION_PLAN, action.approval_request))
        if isinstance(action, UserInputRequested):
            return replace(state, decision=DecisionView(DecisionKind.USER_INPUT, action.question))
        if isinstance(action, CloseConfirmRequested):
            return replace(state, decision=DecisionView(DecisionKind.CLOSE_CONFIRM, action.session_id))
        if isinstance(action, CloseConfirmDecided):
            return replace(state, decision=None)
        if isinstance(action, (TaskPlanDecided, ActionPlanDecided, UserInputAnswered)):
            return replace(state, decision=None)
        if isinstance(action, QueueChanged):
            return replace(state, queue=action.items)
        if isinstance(action, ComposerChanged):
            cursor = len(action.draft) if action.cursor is None else action.cursor
            return replace(state, composer=replace(state.composer, draft=action.draft, cursor=cursor))
        if isinstance(action, CancelRequested):
            return replace(state, cancelling=True)
        if isinstance(action, RunCancelled):
            return replace(state, active=None, active_run_id=None, cancelling=False, decision=None)
        if isinstance(action, TurnCompleted):
            return replace(
                state,
                active=None if state.active and state.active.run_id == action.run_id else state.active,
                active_run_id=None if state.active_run_id == action.run_id else state.active_run_id,
                cancelling=False,
                error_active=action.status not in {"completed", "cancelled"},
            )
        if isinstance(action, SummaryAdded):
            return _append(state, ScrollbackEntry(
                action.entry_id, ScrollbackEntryKind.SUMMARY,
                action.content, run_id=action.run_id,
            ))
        if isinstance(action, CommandSucceeded):
            if action.entry_id:
                return _append(state, ScrollbackEntry(
                    action.entry_id, ScrollbackEntryKind.SYSTEM, action.message,
                ), clear_error=True)
            return replace(state, notice=NoticeView(action.message), error_active=False)
        if isinstance(action, CommandFailed):
            return replace(state, notice=NoticeView(action.message, "error"), error_active=True)
        if isinstance(action, NoticeChanged):
            return replace(state, notice=NoticeView(action.message, action.level) if action.message else None)
        if isinstance(action, ReplayStarted):
            return replace(
                state, scrollback=(), active=None, decision=None, notice=None,
                active_run_id=None, terminal_keys=frozenset(), error_active=False,
            )
        if isinstance(action, ReplayItem):
            return _append(state, action.entry)
        return state


def _append(state: ConsoleViewState, entry: ScrollbackEntry, *, clear_error: bool = False) -> ConsoleViewState:
    if any(item.entry_id == entry.entry_id for item in state.scrollback):
        return state
    return replace(
        state, scrollback=state.scrollback + (entry,),
        error_active=False if clear_error else state.error_active,
    )


def _finish_tool(state: ConsoleViewState, action: ToolCompleted | ToolFailed | ToolCancelled) -> ConsoleViewState:
    call_id = action.call_id or (
        state.active.call_id if state.active and state.active.kind == "tool" else None
    )
    key = f"tool-terminal:{action.run_id}:{call_id or action.tool_name}"
    if key in state.terminal_keys:
        return state
    if isinstance(action, ToolCompleted):
        content, status, details = action.summary, action.status, action.details
    elif isinstance(action, ToolFailed):
        content, status, details = action.message, "failed", action.details
    else:
        content, status, details = action.message, "cancelled", {}
    result = _append(state, ScrollbackEntry(
        key, ScrollbackEntryKind.TOOL, content, run_id=action.run_id,
        title=action.tool_name,
        details={"status": status, "call_id": call_id, **details},
        created_at=action.created_at,
    ))
    return replace(
        result,
        active=None if not state.active or state.active.run_id == action.run_id else state.active,
        terminal_keys=result.terminal_keys | {key},
        error_active=isinstance(action, ToolFailed),
    )


def _phase(state: ConsoleViewState) -> ConsolePhase:
    if state.error_active:
        return ConsolePhase.ERROR
    if state.cancelling:
        return ConsolePhase.CANCELLING
    if state.decision is not None:
        return ConsolePhase.WAITING
    if state.active is not None and state.active.kind == "tool":
        return ConsolePhase.TOOL
    if state.active_run_id is not None:
        return ConsolePhase.THINKING
    return ConsolePhase.READY


def _activity(state: ConsoleViewState) -> str:
    if state.decision is not None:
        return {
            DecisionKind.TASK_PLAN: "plan approval required",
            DecisionKind.ACTION_PLAN: "permission required",
            DecisionKind.USER_INPUT: "input required",
            DecisionKind.CLOSE_CONFIRM: "close confirmation",
        }[state.decision.kind]
    return state.active.activity if state.active else ""
