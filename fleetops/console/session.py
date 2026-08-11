"""Interactive controls for a persistent FleetOps Session."""

from __future__ import annotations

from dataclasses import asdict
from enum import StrEnum
import json
import os
from pathlib import Path
import asyncio

from fleetops.agents.fleetops.schemas import FleetOpsResponseStatus
from fleetops.agents.fleetops.plan import TaskPlan, TaskPlanDecision
from fleetops.agents.fleetops.session_store import SessionMode
from fleetops.agents.fleetops.session_schemas import SessionServiceError, SessionTurnResult
from fleetops.application.services.action_plan_service import (
    ApprovalRequest,
    RemoteActionPlanSubject,
)
from fleetops.bootstrap.application import FleetOpsApplication
from fleetops.console.commands import (
    CommandParseError,
    DEFAULT_COMMAND_REGISTRY,
    ParsedCommand,
)
from fleetops.console.display import ConsoleIO
from fleetops.console.renderers import (
    render_action_plan,
    render_error,
    render_task_plan,
    render_turn_summary,
    render_welcome,
)
from fleetops.console.turn_queue import TurnQueue
from fleetops.console.view_model import (
    ActionPlanDecided,
    ActionPlanRequested,
    AssistantCompleted,
    CloseConfirmRequested,
    CloseConfirmDecided,
    CommandFailed,
    CommandSucceeded,
    ComposerChanged,
    ConsoleStarted,
    QueueChanged,
    QueuedTurnView,
    ReplayCompleted,
    ReplayItem,
    ReplayStarted,
    ScrollbackEntry,
    ScrollbackEntryKind,
    SessionClosed,
    SessionDetached,
    SessionSelected,
    SummaryAdded,
    TaskPlanDecided,
    TaskPlanRequested,
    UserInputAnswered,
    UserInputRequested,
    UserPromptAccepted,
)


CONSOLE_ACTOR_ID = "fleetops-console"


class ConsoleExit(StrEnum):
    MENU = "menu"
    PROGRAM = "program"


class OperatorSession:
    def __init__(
        self,
        application: FleetOpsApplication,
        io: ConsoleIO,
        *,
        environment_id: str,
        actor_id: str = CONSOLE_ACTOR_ID,
        model_id: str = "unknown",
        debug: bool = False,
        resume_session_id: str | None = None,
        terminal_size: tuple[int, int] = (100, 24),
    ) -> None:
        self._application = application
        self._io = io
        self._environment_id = environment_id
        self._actor_id = actor_id
        self._session_id: str | None = None
        self._revision: int | None = None
        self._pending_approval: ApprovalRequest | None = None
        self._pending_task_plan: TaskPlan | None = None
        self._mode = SessionMode.APPROVAL_REQUIRED
        self._machine_scope: tuple[str, ...] = ()
        self._cleanup_confirmation = False
        self._turn_queue = TurnQueue()
        self._awaiting_user_input = False
        self._active_turn = False
        self._close_on_exit = False
        self._close_confirmation = False
        self._quit_confirmation = False
        self._input_sequence = 0
        self._model_id = model_id
        self._debug = debug
        self._initial_resume = resume_session_id
        self._terminal_width, self._terminal_height = terminal_size
        self._commands = DEFAULT_COMMAND_REGISTRY
        self._workspace_root = str(
            getattr(application, "default_workspace_root", "")
        )
        self._io.set_cancel_handler(self._cancel_current)
        self._io.dispatch(ConsoleStarted(
            environment_id,
            self._workspace_root,
            self._mode.value,
            model_id,
        ))

    async def run(self) -> ConsoleExit:
        recent = ()
        if hasattr(self._application.sessions, "list_sessions"):
            recent = await self._application.sessions.list_sessions(actor_id=self._actor_id)
        self._io.dispatch(CommandSucceeded(render_welcome(
            workspace=self._workspace_root,
            model=self._model_id,
            environment=self._environment_id,
            mode=self._mode.value,
            debug=self._debug,
            recent_sessions=recent,
            width=self._terminal_width,
            height=self._terminal_height,
        ), "console-welcome"))
        if self._initial_resume:
            session_id, self._initial_resume = self._initial_resume, None
            await self.resume(session_id)
        active: asyncio.Task[None] | None = None
        input_task = asyncio.create_task(self._read_input())
        try:
            while True:
                if active is None and not self._queue_blocked():
                    queued = self._turn_queue.pop()
                    if queued is not None:
                        self._sync_queue()
                        self._io.dispatch(CommandSucceeded(
                            f"Starting queued prompt ({self._turn_queue.size} remaining)"
                        ))
                        active = asyncio.create_task(self._submit(queued.text))
                        self._active_turn = True
                waiting = {input_task}
                if active is not None:
                    waiting.add(active)
                done, _ = await asyncio.wait(
                    waiting, return_when=asyncio.FIRST_COMPLETED
                )
                if active is not None and active in done:
                    try:
                        active.result()
                    except asyncio.CancelledError:
                        await self._refresh_after_cancel()
                        self._io.dispatch(CommandSucceeded("Run cancelled."))
                    active = None
                    self._active_turn = False
                if input_task not in done:
                    continue
                try:
                    user_input = input_task.result()
                except EOFError:
                    await self._cancel_if_active(active)
                    return ConsoleExit.PROGRAM
                input_task = asyncio.create_task(self._read_input())
                if not user_input:
                    continue
                if active is not None:
                    exit_requested = await self._handle_active_input(user_input)
                    if exit_requested:
                        await self._cancel_if_active(active)
                        return ConsoleExit.PROGRAM
                    continue
                result = await self._handle_idle_input(user_input)
                if isinstance(result, ConsoleExit):
                    return result
                if result is not None:
                    active = asyncio.create_task(result)
                    self._active_turn = True
        finally:
            input_task.cancel()
            await asyncio.gather(input_task, return_exceptions=True)
            discarded = self._turn_queue.close()
            if discarded:
                self._io.dispatch(CommandSucceeded(
                    f"Discarded {len(discarded)} queued prompt(s) on exit"
                ))
            if self._close_on_exit:
                await self._close()
            elif self._session_id is not None:
                self._io.event(
                    "console_detached",
                    {"session_id": self._session_id, "revision": self._revision},
                )

    async def _read_input(self) -> str:
        return (await self._io.read("> ")).strip()

    async def _handle_active_input(self, value: str) -> bool:
        parsed = self._commands.parse(value)
        if isinstance(parsed, CommandParseError):
            self._io.dispatch(CommandFailed(parsed.message))
            return False
        if isinstance(parsed, ParsedCommand) and parsed.spec.handler == "quit":
            if not self._quit_confirmation:
                self._quit_confirmation = True
                self._io.dispatch(CommandSucceeded(
                    "A Run is active. Enter /quit again to cancel it and exit."
                ))
                return False
            if parsed.invoked_as.casefold() == "back":
                self._io.dispatch(CommandSucceeded(
                    "/back is deprecated; use /quit. The Session remains resumable."
                ))
            return True
        self._quit_confirmation = False
        if isinstance(parsed, ParsedCommand) and parsed.spec.handler == "cancel":
            await self._cancel_current()
            return False
        if isinstance(parsed, ParsedCommand) and parsed.spec.handler == "queue":
            self._show_queue()
            return False
        if isinstance(parsed, ParsedCommand) and parsed.spec.handler == "drop":
            self._drop_queue(value)
            return False
        if isinstance(parsed, ParsedCommand) and parsed.spec.handler == "edit":
            self._edit_queue(value)
            return False
        if isinstance(parsed, ParsedCommand) and parsed.spec.handler == "help":
            self._show_help(parsed.argument)
            return False
        if parsed is not None:
            self._io.dispatch(CommandFailed(
                "This command is unavailable while a Run is active. "
                "Use /cancel, /queue, /drop, /edit, /help, or /quit."
            ))
            return False
        self._turn_queue.enqueue(value)
        self._sync_queue()
        self._io.dispatch(CommandSucceeded(f"Queued: {self._turn_queue.size}"))
        return False

    async def _handle_idle_input(self, value: str):
        parsed = self._commands.parse(value)
        if isinstance(parsed, CommandParseError):
            self._io.dispatch(CommandFailed(parsed.message))
            return None
        if parsed is None:
            if self._pending_approval is not None:
                self._io.dispatch(CommandFailed(
                    "Permission is waiting for a decision. Use /approve or /deny."
                ))
                return None
            if self._pending_task_plan is not None:
                self._io.dispatch(CommandFailed(
                    "TaskPlan is waiting for a decision. Use /approve-plan, "
                    "/discuss-plan, or /reject-plan."
                ))
                return None
            if self._awaiting_user_input:
                self._awaiting_user_input = False
                self._io.dispatch(UserInputAnswered())
            return self._submit(value)

        available, reason = self._commands.available(parsed.spec, self._io.state)
        if not available:
            self._io.dispatch(CommandFailed(reason or "Command unavailable."))
            return None
        handler = parsed.spec.handler
        command_value = f"/{parsed.spec.name}" + (f" {parsed.argument}" if parsed.argument else "")
        if handler == "quit":
            if parsed.invoked_as.casefold() == "back":
                self._io.dispatch(CommandSucceeded(
                    "/back is deprecated; use /quit. The Session remains resumable."
                ))
            return ConsoleExit.PROGRAM
        if handler == "help":
            self._show_help(parsed.argument)
        elif handler == "new":
            self._new_console()
        elif handler == "cancel":
            await self._cancel_current()
        elif handler == "queue":
            self._show_queue()
        elif handler == "drop":
            self._drop_queue(command_value)
        elif handler == "edit":
            self._edit_queue(command_value)
        elif handler == "workspace":
            await self._handle_workspace(command_value)
        elif handler == "mode":
            await self._handle_mode(command_value)
        elif handler == "machines":
            self._show_machines()
        elif handler == "scope":
            await self._handle_scope(command_value)
        elif handler == "approve_plan":
            return self._approve_task_plan()
        elif handler == "discuss_plan":
            await self._decide_task_plan(TaskPlanDecision.DISCUSS)
        elif handler == "reject_plan":
            await self._decide_task_plan(TaskPlanDecision.REJECT)
        elif handler == "approve_step":
            await self._handle_approve_step(command_value)
        elif handler == "reject_step":
            await self._handle_reject_step(command_value)
        elif handler == "history":
            self._show_history()
        elif handler == "session":
            await self._show_session()
        elif handler == "sessions":
            await self._list_sessions()
        elif handler == "resume":
            await self._resume_session(command_value)
        elif handler == "storage":
            await self._show_storage()
        elif handler == "export":
            await self._export_session(command_value)
        elif handler == "cleanup":
            await self._prepare_cleanup()
        elif handler == "cleanup_confirm":
            await self._confirm_cleanup(command_value)
        elif handler == "approve":
            return self._approve()
        elif handler == "deny":
            await self._deny()
        elif handler == "details":
            self._show_details(parsed.argument)
        elif handler == "close":
            await self._handle_close(parsed.argument)
        return None

    def _queue_blocked(self) -> bool:
        return bool(
            self._pending_approval
            or self._pending_task_plan
            or self._awaiting_user_input
        )

    def toolbar_status(self) -> str:
        footer = self._io.state.footer
        parts = [footer.phase.value.upper()]
        if footer.activity:
            parts.append(footer.activity)
        if footer.queue_size:
            parts.append(f"queue {footer.queue_size}")
        parts.extend((footer.mode, footer.model))
        return " | ".join(parts)

    async def _cancel_current(self) -> None:
        from fleetops.console.view_model import CancelRequested

        if self._session_id is None:
            try:
                result = await self._application.sessions.cancel_actor_run(
                    actor_id=self._actor_id
                )
                self._session_id = result.session_id
                self._io.dispatch(CancelRequested())
                self._io.dispatch(CommandSucceeded("Cancellation requested."))
            except SessionServiceError as exc:
                if exc.code.value == "no_active_run":
                    self._io.dispatch(CommandFailed("No active Run."))
                else:
                    raise
                self._io.dispatch(CommandSucceeded("Cancellation not required."))
            return
        try:
            await self._application.sessions.cancel_run(
                session_id=self._session_id, actor_id=self._actor_id
            )
            self._io.dispatch(CancelRequested())
            self._io.dispatch(CommandSucceeded("Cancellation requested."))
        except SessionServiceError as exc:
            if exc.code.value == "no_active_run":
                self._io.dispatch(CommandFailed("No active Run."))
            else:
                raise

    async def _cancel_if_active(self, active: asyncio.Task[None] | None) -> None:
        if active is None or active.done():
            return
        await self._cancel_current()
        await asyncio.gather(active, return_exceptions=True)

    async def _refresh_after_cancel(self) -> None:
        if self._session_id is None:
            return
        metadata = await self._application.sessions.get_session(
            session_id=self._session_id, actor_id=self._actor_id
        )
        self._revision = metadata.revision

    def _show_queue(self) -> None:
        if not self._turn_queue.items:
            self._io.dispatch(CommandSucceeded("Queue is empty."))
            return
        lines = []
        for index, item in enumerate(self._turn_queue.items, start=1):
            preview = " ".join(item.text.split())
            lines.append(f"[{index}] {preview[:120]}")
        self._io.dispatch(CommandSucceeded("\n".join(lines), "queue-view"))

    def _drop_queue(self, value: str) -> None:
        parts = value.split()
        if len(parts) != 2 or not parts[1].isdigit():
            self._io.dispatch(CommandFailed("Usage: /drop <n>"))
            return
        removed = self._turn_queue.remove(int(parts[1]))
        if removed is None:
            self._io.dispatch(CommandFailed("Queued item was not found."))
        else:
            self._sync_queue()
            self._io.dispatch(CommandSucceeded(f"Dropped: {removed.text}"))

    def _edit_queue(self, value: str) -> None:
        parts = value.split()
        if len(parts) != 2 or not parts[1].isdigit():
            self._io.dispatch(CommandFailed("Usage: /edit <n>"))
            return
        removed = self._turn_queue.remove(int(parts[1]))
        if removed is None:
            self._io.dispatch(CommandFailed("Queued item was not found."))
            return
        self._sync_queue()
        self._io.dispatch(ComposerChanged(removed.text))
        self._io.dispatch(CommandSucceeded("Queued prompt moved to the composer."))

    def _sync_queue(self) -> None:
        self._io.dispatch(QueueChanged(tuple(
            QueuedTurnView(item.queue_id, item.text)
            for item in self._turn_queue.items
        )))

    def _new_console(self) -> None:
        self._session_id = None
        self._revision = None
        self._pending_approval = None
        self._pending_task_plan = None
        self._awaiting_user_input = False
        self._close_confirmation = False
        self._io.dispatch(SessionDetached())
        self._io.dispatch(ConsoleStarted(
            self._environment_id, self._workspace_root,
            self._mode.value, self._model_id,
        ))
        self._io.dispatch(CommandSucceeded("Blank Console ready."))

    async def _submit(self, user_input: str) -> None:
        self._input_sequence += 1
        self._io.dispatch(UserPromptAccepted(
            f"local-user:{self._input_sequence}", user_input,
        ))
        if self._session_id is None:
            result = await self._application.sessions.start_session(
                query=user_input,
                environment_id=self._environment_id,
                actor_id=self._actor_id,
                workspace_root=self._workspace_root or None,
                mode=self._mode,
                machine_scope=self._machine_scope,
            )
        else:
            assert self._revision is not None
            result = await self._application.sessions.submit_message(
                session_id=self._session_id,
                user_input=user_input,
                actor_id=self._actor_id,
                expected_revision=self._revision,
            )
        self._accept_result(result)

    async def _approve_task_plan(self) -> None:
        if self._pending_task_plan is None:
            self._io.dispatch(CommandFailed("No TaskPlan is waiting for approval."))
            return
        assert self._session_id is not None and self._revision is not None
        plan = self._pending_task_plan
        self._pending_task_plan = None
        self._io.dispatch(TaskPlanDecided("approve"))
        try:
            result = await self._application.sessions.approve_task_plan(
                session_id=self._session_id,
                plan_revision=plan.revision,
                actor_id=self._actor_id,
                expected_revision=self._revision,
            )
        except BaseException:
            self._pending_task_plan = plan
            self._io.dispatch(TaskPlanRequested(plan))
            raise
        self._accept_result(result)

    async def _decide_task_plan(self, decision: TaskPlanDecision) -> None:
        if self._pending_task_plan is None:
            self._io.dispatch(CommandFailed("No TaskPlan is waiting for a decision."))
            return
        assert self._session_id is not None and self._revision is not None
        metadata = await self._application.sessions.decide_task_plan(
            session_id=self._session_id,
            plan_revision=self._pending_task_plan.revision,
            decision=decision,
            actor_id=self._actor_id,
            expected_revision=self._revision,
        )
        self._revision = metadata.revision
        self._pending_task_plan = None
        self._io.dispatch(TaskPlanDecided(decision.value))
        self._io.dispatch(CommandSucceeded(
            "TaskPlan returned for discussion."
            if decision is TaskPlanDecision.DISCUSS
            else "TaskPlan rejected; Session closed."
        ))

    async def _approve(self) -> None:
        if self._pending_approval is None:
            self._io.dispatch(CommandFailed("No ActionPlan is waiting for approval."))
            return
        assert self._session_id is not None and self._revision is not None
        plan = self._pending_approval.plan
        subject = self._pending_approval.subject
        if isinstance(subject, RemoteActionPlanSubject):
            if any(
                item.approval.value == "pending"
                for item in subject.step_approvals
            ):
                self._io.dispatch(CommandFailed(
                    "Decide every pending step before using /approve."
                ))
                return
            if not any(
                item.approval.value == "approved"
                for item in subject.step_approvals
            ):
                self._io.dispatch(CommandSucceeded(
                    "No steps were approved; treating the plan as rejected."
                ))
                await self._deny()
                return
        approval = self._pending_approval
        self._pending_approval = None
        self._io.dispatch(ActionPlanDecided("approve"))
        try:
            result = await self._application.sessions.approve_action(
                session_id=self._session_id,
                plan_id=plan.plan_id,
                action_plan_hash=plan.action_plan_hash,
                actor_id=self._actor_id,
                expected_revision=self._revision,
            )
        except BaseException:
            self._pending_approval = approval
            self._io.dispatch(ActionPlanRequested(approval))
            raise
        self._accept_result(result)

    async def _deny(self) -> None:
        if self._pending_approval is None:
            self._io.dispatch(CommandFailed("No ActionPlan is waiting for approval."))
            return
        assert self._session_id is not None and self._revision is not None
        plan = self._pending_approval.plan
        metadata = await self._application.sessions.deny_action(
            session_id=self._session_id,
            plan_id=plan.plan_id,
            action_plan_hash=plan.action_plan_hash,
            actor_id=self._actor_id,
            expected_revision=self._revision,
        )
        self._revision = metadata.revision
        self._pending_approval = None
        self._io.dispatch(ActionPlanDecided("deny"))
        message = "Action plan was denied."
        self._io.event(
            "session_action_denied",
            {
                "session_id": self._session_id,
                "revision": self._revision,
                "plan_id": plan.plan_id,
                "action_plan_hash": plan.action_plan_hash,
            },
        )
        self._io.dispatch(CommandSucceeded(message, f"action-denied:{plan.plan_id}"))

    def _accept_result(self, result: SessionTurnResult) -> None:
        self._session_id = result.session_id
        self._revision = result.revision
        response = result.response
        self._io.dispatch(SessionSelected(
            session_id=result.session_id,
            revision=result.revision,
            environment=self._environment_id,
            workspace=self._workspace_root,
            mode=self._mode.value,
            model=self._model_id,
            phase=response.status.value,
        ))
        self._io.event(
            "session_turn_result",
            {
                "session_id": result.session_id,
                "run_id": result.run_id,
                "revision": result.revision,
                "session_status": result.session_status.value,
                "response": response.model_dump(mode="json"),
            },
        )
        if response.status is FleetOpsResponseStatus.NEEDS_USER_INPUT:
            self._awaiting_user_input = True
            assert response.user_input_request is not None
            message = response.user_input_request.question
            self._io.dispatch(UserInputRequested(message))
        elif response.status is FleetOpsResponseStatus.NEEDS_APPROVAL:
            assert response.approval_request is not None
            self._pending_approval = response.approval_request
            message = render_action_plan(
                response.approval_request.plan,
                response.approval_request.subject,
            )
            self._io.dispatch(ActionPlanRequested(response.approval_request))
        elif response.status is FleetOpsResponseStatus.NEEDS_PLAN_APPROVAL:
            assert response.task_plan is not None
            self._pending_task_plan = response.task_plan
            message = render_task_plan(response.task_plan)
            self._io.dispatch(TaskPlanRequested(response.task_plan))
        else:
            assert response.answer is not None
            message = response.answer
            self._io.dispatch(AssistantCompleted(result.run_id, message))
        if response.change_ledger.changes:
            self._io.dispatch(CommandSucceeded(
                "Change Ledger: "
                + json.dumps(
                    {
                        "files": list(response.change_ledger.files),
                        "lines_added": response.change_ledger.lines_added,
                        "lines_deleted": response.change_ledger.lines_deleted,
                        "verifications": [
                            item.model_dump(mode="json")
                            for item in response.change_ledger.verifications
                        ],
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
                f"change-ledger:{result.run_id}",
            ))
        if response.status is FleetOpsResponseStatus.UNABLE_TO_COMPLETE:
            assert response.termination is not None
            self._io.dispatch(CommandFailed(render_error(
                message,
                code=response.error_code,
                completed=(
                    "ActionPlan created" if response.termination.action_plan_created
                    else "none"
                ),
                next_action="Inspect the workspace and use /details before retrying.",
            ), response.error_code))
        self._io.dispatch(SummaryAdded(
            entry_id=f"turn-summary:{result.run_id}",
            run_id=result.run_id,
            content=render_turn_summary(
                agent="fleetops-agent",
                model=self._model_id,
                duration_seconds=None,
                input_tokens=None,
                output_tokens=None,
                tools=len(response.capability_observations),
                status=(
                    "failed"
                    if response.status is FleetOpsResponseStatus.UNABLE_TO_COMPLETE
                    else "completed"
                ),
                files_changed=len(response.change_ledger.files),
            ).removeprefix("▣ "),
        ))

    def _show_help(self, command: str = "") -> None:
        self._io.dispatch(CommandSucceeded(
            self._commands.help_text(command.strip() or None),
            f"help:{command.strip() or 'all'}",
        ))
    async def _handle_workspace(self, user_input: str) -> None:
        parts = user_input.split(maxsplit=1)
        if len(parts) == 1:
            ws = self._workspace_root or "not set"
            self._io.dispatch(CommandSucceeded(f"Current workspace: {ws}"))
            return
        path = parts[1].strip()
        if not os.path.isabs(path):
            self._io.dispatch(CommandFailed("Workspace path must be absolute."))
            return
        if not os.path.isdir(path):
            self._io.dispatch(CommandFailed(f"Directory does not exist: {path}"))
            return
        resolved = os.path.realpath(path)
        if self._session_id is not None:
            assert self._revision is not None
            metadata = await self._application.sessions.set_workspace(
                session_id=self._session_id,
                workspace_root=resolved,
                actor_id=self._actor_id,
                expected_revision=self._revision,
            )
            self._revision = metadata.revision
            self._pending_approval = None
        self._workspace_root = resolved
        self._io.dispatch(CommandSucceeded(f"Workspace set to {resolved}"))
        self._io.event("workspace_changed", {"workspace_root": resolved})

    async def _handle_mode(self, user_input: str) -> None:
        parts = user_input.split(maxsplit=1)
        if len(parts) == 1:
            self._io.dispatch(CommandSucceeded(f"Current mode: {self._mode.value}"))
            return
        aliases = {
            "default": SessionMode.APPROVAL_REQUIRED,
            "full-auto": SessionMode.FULL_AUTO,
        }
        mode = aliases.get(parts[1].strip().lower())
        if mode is None:
            self._io.dispatch(CommandFailed("Mode must be default or full-auto."))
            return
        if self._session_id is not None:
            assert self._revision is not None
            metadata = await self._application.sessions.set_mode(
                session_id=self._session_id,
                mode=mode,
                actor_id=self._actor_id,
                expected_revision=self._revision,
            )
            self._revision = metadata.revision
        self._mode = mode
        self._io.dispatch(CommandSucceeded(f"Mode set to {mode.value}"))

    def _show_machines(self) -> None:
        self._io.dispatch(CommandSucceeded(
            json.dumps(
                list(self._application.sessions.list_machines()),
                ensure_ascii=False, indent=2, default=str,
            ),
            "machines-view",
        ))

    async def _handle_scope(self, user_input: str) -> None:
        parts = user_input.split(maxsplit=1)
        if len(parts) == 1:
            value = ", ".join(self._machine_scope) or "empty"
            self._io.dispatch(CommandSucceeded(f"Current machine scope: {value}"))
            return
        raw = parts[1].strip()
        requested = () if raw.lower() == "clear" else tuple(
            item.strip() for item in raw.split(",") if item.strip()
        )
        known = {
            str(item["machine_id"])
            for item in self._application.sessions.list_machines()
        }
        unknown = tuple(sorted(set(requested) - known))
        if unknown:
            self._io.dispatch(CommandFailed(
                "Unknown machine IDs: " + ", ".join(unknown)
            ))
            return
        normalized = tuple(sorted(set(requested)))
        if self._session_id is not None:
            assert self._revision is not None
            metadata = await self._application.sessions.set_machine_scope(
                session_id=self._session_id,
                machine_ids=normalized,
                actor_id=self._actor_id,
                expected_revision=self._revision,
            )
            self._revision = metadata.revision
            self._pending_approval = None
            self._pending_task_plan = None
        self._machine_scope = normalized
        value = ", ".join(normalized) or "empty"
        self._io.dispatch(CommandSucceeded(f"Machine scope set to: {value}"))

    async def _handle_approve_step(self, user_input: str) -> None:
        await self._handle_step_decision(user_input, approved=True)

    async def _handle_reject_step(self, user_input: str) -> None:
        await self._handle_step_decision(user_input, approved=False)

    async def _handle_step_decision(
        self, user_input: str, *, approved: bool
    ) -> None:
        if self._pending_approval is None:
            self._io.dispatch(CommandFailed("No ActionPlan is waiting for approval."))
            return
        parts = user_input.split()
        if len(parts) != 2 or not parts[1].isdigit():
            self._io.dispatch(CommandFailed("Usage: /approve-step <n> or /reject-step <n>"))
            return
        index = int(parts[1]) - 1
        subject = self._pending_approval.subject
        if not isinstance(subject, RemoteActionPlanSubject):
            self._io.dispatch(CommandFailed("This plan only supports whole-call approval."))
            return
        approvals = subject.step_approvals
        if index < 0 or index >= len(approvals):
            self._io.dispatch(CommandFailed("Step number is out of range."))
            return
        assert self._session_id is not None and self._revision is not None
        plan = self._pending_approval.plan
        update = await self._application.sessions.decide_action_step(
            session_id=self._session_id,
            plan_id=plan.plan_id,
            action_plan_hash=plan.action_plan_hash,
            step_id=approvals[index].step_id,
            approved=approved,
            actor_id=self._actor_id,
            expected_revision=self._revision,
        )
        self._revision = update.revision
        self._pending_approval = update.approval_request
        self._io.dispatch(ActionPlanRequested(update.approval_request))

    def _show_history(self) -> None:
        visible = tuple(
            entry for entry in self._io.state.scrollback
            if entry.kind in {
                ScrollbackEntryKind.USER,
                ScrollbackEntryKind.ASSISTANT,
                ScrollbackEntryKind.TOOL,
            }
        )
        if not visible:
            self._io.dispatch(CommandSucceeded("No visible conversation history."))
            return
        lines = [
            f"[{index}] {entry.kind.value}> {entry.content}"
            for index, entry in enumerate(visible, start=1)
        ]
        self._io.dispatch(CommandSucceeded("\n".join(lines), "history-view"))

    async def _show_session(self) -> None:
        if self._session_id is None:
            self._io.dispatch(CommandFailed("No Session is selected."))
            return
        metadata = await self._application.sessions.get_session(
            session_id=self._session_id,
            actor_id=self._actor_id,
        )
        value = metadata.model_dump(mode="json")
        value["transcript"] = self._io.transcript_path
        self._io.dispatch(CommandSucceeded(
            json.dumps(value, ensure_ascii=False, indent=2, default=str),
            "session-view",
        ))

    async def _list_sessions(self) -> None:
        sessions = await self._application.sessions.list_sessions(
            actor_id=self._actor_id
        )
        self._io.dispatch(CommandSucceeded(json.dumps(
            [item.model_dump(mode="json") for item in sessions[:20]],
            ensure_ascii=False, indent=2, default=str,
        ), "sessions-view"))

    async def _resume_session(self, user_input: str) -> None:
        parts = user_input.split(maxsplit=1)
        if len(parts) != 2 or not parts[1].strip():
            self._io.dispatch(CommandFailed("Usage: /resume <session-id>"))
            return
        await self.resume(parts[1].strip())

    async def resume(self, session_id: str) -> None:
        resumed = await self._application.sessions.resume_session(
            session_id=session_id, actor_id=self._actor_id
        )
        metadata = resumed.metadata
        self._session_id = metadata.session_id
        self._revision = metadata.revision
        self._workspace_root = metadata.workspace_root or ""
        self._machine_scope = metadata.machine_scope
        self._mode = SessionMode(metadata.mode)
        self._model_id = metadata.model_id
        self._pending_task_plan = resumed.task_plan
        self._pending_approval = resumed.approval_request
        self._awaiting_user_input = False
        self._io.event("console_replay_started", {"session_id": metadata.session_id})
        self._io.dispatch(ReplayStarted())
        self._io.dispatch(SessionSelected(
            session_id=metadata.session_id,
            revision=metadata.revision,
            environment=metadata.environment_id,
            workspace=metadata.workspace_root or "",
            mode=metadata.mode,
            model=metadata.model_id,
            phase=metadata.phase,
        ))
        kind_map = {
            "user": ScrollbackEntryKind.USER,
            "assistant": ScrollbackEntryKind.ASSISTANT,
            "tool": ScrollbackEntryKind.TOOL,
            "system": ScrollbackEntryKind.SYSTEM,
        }
        for item in resumed.replay:
            content = item.content or ""
            details: dict[str, object] = {}
            if item.kind == "tool":
                details = {
                    "status": item.tool_status,
                    **(item.tool_summary or {}),
                }
                if not content and item.tool_summary:
                    content = json.dumps(
                        item.tool_summary, ensure_ascii=False, separators=(",", ":"),
                    )
            self._io.dispatch(ReplayItem(ScrollbackEntry(
                entry_id=item.entry_id,
                kind=kind_map[item.kind],
                content=content,
                run_id=item.run_id,
                title=item.tool_name,
                details=details,
                created_at=item.created_at,
            )))
        self._io.dispatch(ReplayCompleted())
        self._io.event("console_replay_completed", {
            "session_id": metadata.session_id,
            "entry_count": len(resumed.replay),
        })
        self._io.dispatch(CommandSucceeded(
            f"Session resumed: {metadata.session_id} "
            f"phase={metadata.phase} revision={metadata.revision}"
        ))
        if resumed.task_plan is not None:
            self._io.dispatch(TaskPlanRequested(resumed.task_plan))
        if resumed.approval_request is not None:
            self._io.dispatch(ActionPlanRequested(resumed.approval_request))

    def _show_details(self, entry_id: str) -> None:
        if self._pending_task_plan is not None:
            self._io.dispatch(CommandSucceeded(
                render_task_plan(self._pending_task_plan, details=True),
                "task-plan-details",
            ))
            return
        if self._pending_approval is not None:
            self._io.dispatch(CommandSucceeded(
                render_action_plan(
                    self._pending_approval.plan,
                    self._pending_approval.subject,
                    details=True,
                ),
                "action-plan-details",
            ))
            return
        if entry_id:
            entry = next(
                (item for item in self._io.state.scrollback if item.entry_id == entry_id),
                None,
            )
            if entry is not None:
                self._io.dispatch(CommandSucceeded(
                    json.dumps(entry.details, ensure_ascii=False, indent=2, default=str),
                    f"details:{entry_id}",
                ))
                return
        self._io.dispatch(CommandFailed("No details are available."))

    async def _handle_close(self, argument: str = "") -> None:
        if self._session_id is None:
            self._io.dispatch(CommandFailed("No Session is selected."))
            return
        if argument.strip().casefold() == "cancel":
            self._close_confirmation = False
            self._io.dispatch(CloseConfirmDecided(False))
            self._io.dispatch(CommandSucceeded("Session close cancelled."))
            return
        if not self._close_confirmation:
            self._close_confirmation = True
            self._io.dispatch(CloseConfirmRequested(self._session_id))
            self._io.dispatch(CommandSucceeded(
                "Close this persistent Session? Enter /close again to confirm."
            ))
            return
        await self._close()
        self._io.dispatch(CloseConfirmDecided(True))
        self._session_id = None
        self._revision = None
        self._pending_approval = None
        self._pending_task_plan = None
        self._awaiting_user_input = False
        self._close_confirmation = False
        self._io.dispatch(SessionClosed())
        self._io.dispatch(ConsoleStarted(
            self._environment_id, self._workspace_root,
            self._mode.value, self._model_id,
        ))
        self._io.dispatch(CommandSucceeded("Session closed. Blank Console ready."))

    async def _show_storage(self) -> None:
        if self._session_id is None:
            self._io.dispatch(CommandFailed("No Session is selected."))
            return
        usage = await self._application.sessions.get_storage_usage(
            session_id=self._session_id, actor_id=self._actor_id
        )
        self._io.dispatch(CommandSucceeded(
            json.dumps(asdict(usage), ensure_ascii=False, indent=2),
            "storage-view",
        ))

    async def _export_session(self, user_input: str) -> None:
        if self._session_id is None:
            self._io.dispatch(CommandFailed("No Session is selected."))
            return
        parts = user_input.split(maxsplit=1)
        if len(parts) != 2:
            self._io.dispatch(CommandFailed("Usage: /export <absolute-path>"))
            return
        destination = Path(parts[1]).expanduser()
        if not destination.is_absolute():
            self._io.dispatch(CommandFailed("Export path must be absolute."))
            return
        manifest = await self._application.sessions.export_session(
            session_id=self._session_id,
            actor_id=self._actor_id,
            destination=destination,
        )
        self._io.dispatch(CommandSucceeded(f"Session exported: {manifest}"))

    async def _prepare_cleanup(self) -> None:
        if self._session_id is None:
            self._io.dispatch(CommandFailed("No Session is selected."))
            return
        usage = await self._application.sessions.get_storage_usage(
            session_id=self._session_id, actor_id=self._actor_id
        )
        self._io.dispatch(CommandSucceeded(
            "Cleanup scope:\n" + json.dumps(
                asdict(usage), ensure_ascii=False, indent=2,
            ),
            "cleanup-preview",
        ))
        self._cleanup_confirmation = True
        self._io.dispatch(CommandSucceeded(
            "Cleanup deletes messages, Runs, plans, authorizations, ToolCalls, "
            f"and Artifacts. Confirm with /cleanup-confirm {self._session_id}"
        ))

    async def _confirm_cleanup(self, user_input: str) -> None:
        parts = user_input.split()
        if (
            not self._cleanup_confirmation
            or self._session_id is None
            or len(parts) != 2
            or parts[1] != self._session_id
        ):
            self._io.dispatch(CommandFailed(
                "Cleanup confirmation is invalid; use /cleanup first."
            ))
            return
        assert self._revision is not None
        removed = await self._application.sessions.cleanup_session_data(
            session_id=self._session_id,
            actor_id=self._actor_id,
            expected_revision=self._revision,
        )
        self._io.dispatch(CommandSucceeded(
            "Session data cleaned: "
            f"messages={removed.message_count}, artifacts={removed.artifact_count}, "
            f"bytes={removed.artifact_bytes}"
        ))
        self._session_id = None
        self._revision = None
        self._pending_approval = None
        self._pending_task_plan = None
        self._cleanup_confirmation = False

    async def _close(self) -> None:
        if self._session_id is None:
            return
        try:
            metadata = await self._application.sessions.get_session(
                session_id=self._session_id,
                actor_id=self._actor_id,
            )
            await self._application.sessions.close_session(
                session_id=self._session_id,
                actor_id=self._actor_id,
                expected_revision=metadata.revision,
            )
            self._io.event(
                "session_closed",
                {
                    "session_id": self._session_id,
                    "revision": metadata.revision + 1,
                },
            )
        except SessionServiceError:
            pass
