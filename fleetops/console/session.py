"""Interactive controls for a persistent FleetOps Session."""

from __future__ import annotations

from dataclasses import asdict, dataclass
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
from fleetops.console.display import ConsoleIO, render_action_plan
from fleetops.console.turn_queue import TurnQueue


CONSOLE_ACTOR_ID = "fleetops-console"


class ConsoleExit(StrEnum):
    MENU = "menu"
    PROGRAM = "program"


@dataclass(frozen=True, slots=True)
class ConversationEntry:
    role: str
    content: str


class OperatorSession:
    def __init__(
        self,
        application: FleetOpsApplication,
        io: ConsoleIO,
        *,
        environment_id: str,
        actor_id: str = CONSOLE_ACTOR_ID,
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
        self._history: list[ConversationEntry] = []
        self._cleanup_confirmation = False
        self._turn_queue = TurnQueue()
        self._awaiting_user_input = False
        self._active_turn = False
        self._close_on_exit = False
        self._workspace_root = str(
            getattr(application, "default_workspace_root", "")
        )
        self._io.set_cancel_handler(self._cancel_current)

    async def run(self) -> ConsoleExit:
        self._io.heading("FleetOps Operator Console")
        self._io.line(
            "输入问题开始对话；/help 查看命令；/back 返回菜单；/quit 退出。"
        )
        active: asyncio.Task[None] | None = None
        input_task = asyncio.create_task(self._read_input())
        try:
            while True:
                if active is None and not self._queue_blocked():
                    queued = self._turn_queue.pop()
                    if queued is not None:
                        self._io.line(
                            f"FleetOps> starting queued prompt ({self._turn_queue.size} remaining)"
                        )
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
                        self._io.line("\nFleetOps> cancelled")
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
                self._io.line(
                    f"FleetOps> discarded {len(discarded)} queued prompt(s) on exit"
                )
            if self._close_on_exit:
                await self._close()
            elif self._session_id is not None:
                self._io.event(
                    "console_detached",
                    {"session_id": self._session_id, "revision": self._revision},
                )

    async def _read_input(self) -> str:
        ws_label = f"[workspace: {self._workspace_root}] " if self._workspace_root else ""
        return (await self._io.read(f"FleetOps> {ws_label}You> ")).strip()

    async def _handle_active_input(self, value: str) -> bool:
        if value in {"/quit", "/exit", "quit", "exit"}:
            return True
        if value == "/cancel":
            await self._cancel_current()
            return False
        if value == "/queue":
            self._show_queue()
            return False
        if value.startswith("/drop"):
            self._drop_queue(value)
            return False
        if value.startswith("/"):
            self._io.line("FleetOps> 当前 Run 活跃；可使用 /cancel、/queue 或 /drop <n>。")
            return False
        self._turn_queue.enqueue(value)
        self._io.line(f"FleetOps> queued: {self._turn_queue.size}")
        return False

    async def _handle_idle_input(self, value: str):
        if value in {"/quit", "/exit", "quit", "exit"}:
            return ConsoleExit.PROGRAM
        if value == "/back":
            self._close_on_exit = True
            return ConsoleExit.MENU
        if value == "/cancel":
            await self._cancel_current()
        elif value == "/queue":
            self._show_queue()
        elif value.startswith("/drop"):
            self._drop_queue(value)
        elif value == "/help":
            self._show_help()
        elif value.startswith("/workspace"):
            await self._handle_workspace(value)
        elif value.startswith("/mode"):
            await self._handle_mode(value)
        elif value == "/machines":
            self._show_machines()
        elif value.startswith("/scope"):
            await self._handle_scope(value)
        elif value == "/approve-plan":
            return self._approve_task_plan()
        elif value == "/discuss-plan":
            await self._decide_task_plan(TaskPlanDecision.DISCUSS)
        elif value == "/reject-plan":
            await self._decide_task_plan(TaskPlanDecision.REJECT)
        elif value.startswith("/approve-step"):
            await self._handle_approve_step(value)
        elif value.startswith("/reject-step"):
            await self._handle_reject_step(value)
        elif value == "/history":
            self._show_history()
        elif value == "/session":
            await self._show_session()
        elif value == "/sessions":
            await self._list_sessions()
        elif value.startswith("/resume"):
            await self._resume_session(value)
        elif value == "/storage":
            await self._show_storage()
        elif value.startswith("/export"):
            await self._export_session(value)
        elif value == "/cleanup":
            await self._prepare_cleanup()
        elif value.startswith("/cleanup-confirm"):
            await self._confirm_cleanup(value)
        elif value == "/approve":
            return self._approve()
        elif value == "/deny":
            await self._deny()
        elif self._pending_approval is not None:
            self._io.line("FleetOps> 当前精确计划正在等待决定，请输入 /approve 或 /deny。")
        elif self._pending_task_plan is not None:
            self._io.line(
                "FleetOps> 当前 TaskPlan 正在等待决定，请使用 "
                "/approve-plan、/discuss-plan 或 /reject-plan。"
            )
        else:
            self._awaiting_user_input = False
            return self._submit(value)
        return None

    def _queue_blocked(self) -> bool:
        return bool(
            self._pending_approval
            or self._pending_task_plan
            or self._awaiting_user_input
        )

    def toolbar_status(self) -> str:
        if self._pending_approval or self._pending_task_plan:
            state = "waiting for decision"
        elif self._awaiting_user_input:
            state = "waiting for input"
        elif self._active_turn:
            state = "running"
        else:
            state = "idle"
        return f"{state} | queued: {self._turn_queue.size}"

    async def _cancel_current(self) -> None:
        if self._session_id is None:
            try:
                result = await self._application.sessions.cancel_actor_run(
                    actor_id=self._actor_id
                )
                self._session_id = result.session_id
                self._io.line("FleetOps> cancellation requested")
            except SessionServiceError as exc:
                if exc.code.value == "no_active_run":
                    self._io.line("FleetOps> 当前没有活跃 Run。")
                else:
                    raise
            return
        try:
            await self._application.sessions.cancel_run(
                session_id=self._session_id, actor_id=self._actor_id
            )
            self._io.line("FleetOps> cancellation requested")
        except SessionServiceError as exc:
            if exc.code.value == "no_active_run":
                self._io.line("FleetOps> 当前没有活跃 Run。")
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
            self._io.line("FleetOps> queue is empty")
            return
        for index, item in enumerate(self._turn_queue.items, start=1):
            self._io.line(f"FleetOps> [{index}] {item.text}")

    def _drop_queue(self, value: str) -> None:
        parts = value.split()
        if len(parts) != 2 or not parts[1].isdigit():
            self._io.line("FleetOps> usage: /drop <n>")
            return
        removed = self._turn_queue.remove(int(parts[1]))
        if removed is None:
            self._io.line("FleetOps> queued item was not found")
        else:
            self._io.line(f"FleetOps> dropped: {removed.text}")

    async def _submit(self, user_input: str) -> None:
        self._history.append(ConversationEntry("You", user_input))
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
            self._io.line("FleetOps> 当前没有等待批准的 TaskPlan。")
            return
        assert self._session_id is not None and self._revision is not None
        result = await self._application.sessions.approve_task_plan(
            session_id=self._session_id,
            plan_revision=self._pending_task_plan.revision,
            actor_id=self._actor_id,
            expected_revision=self._revision,
        )
        self._pending_task_plan = None
        self._accept_result(result)

    async def _decide_task_plan(self, decision: TaskPlanDecision) -> None:
        if self._pending_task_plan is None:
            self._io.line("FleetOps> 当前没有等待决定的 TaskPlan。")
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
        self._io.line(
            "FleetOps> TaskPlan 已退回讨论。"
            if decision is TaskPlanDecision.DISCUSS
            else "FleetOps> TaskPlan 已拒绝，Session 已关闭。"
        )

    async def _approve(self) -> None:
        if self._pending_approval is None:
            self._io.line("FleetOps> 当前没有等待审批的计划。")
            return
        assert self._session_id is not None and self._revision is not None
        plan = self._pending_approval.plan
        subject = self._pending_approval.subject
        if isinstance(subject, RemoteActionPlanSubject):
            if any(
                item.approval.value == "pending"
                for item in subject.step_approvals
            ):
                self._io.line(
                    "FleetOps> 请先逐条处理所有待审批步骤，再输入 /approve 执行已批准步骤。"
                )
                return
            if not any(
                item.approval.value == "approved"
                for item in subject.step_approvals
            ):
                self._io.line("FleetOps> 没有已批准步骤，计划将按拒绝处理。")
                await self._deny()
                return
        self._history.append(ConversationEntry("You", "/approve"))
        result = await self._application.sessions.approve_action(
            session_id=self._session_id,
            plan_id=plan.plan_id,
            action_plan_hash=plan.action_plan_hash,
            actor_id=self._actor_id,
            expected_revision=self._revision,
        )
        self._pending_approval = None
        self._accept_result(result)

    async def _deny(self) -> None:
        if self._pending_approval is None:
            self._io.line("FleetOps> 当前没有等待审批的计划。")
            return
        assert self._session_id is not None and self._revision is not None
        plan = self._pending_approval.plan
        self._history.append(ConversationEntry("You", "/deny"))
        metadata = await self._application.sessions.deny_action(
            session_id=self._session_id,
            plan_id=plan.plan_id,
            action_plan_hash=plan.action_plan_hash,
            actor_id=self._actor_id,
            expected_revision=self._revision,
        )
        self._revision = metadata.revision
        self._pending_approval = None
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
        self._history.append(ConversationEntry("FleetOps", message))
        self._io.line(f"FleetOps> {message}")

    def _accept_result(self, result: SessionTurnResult) -> None:
        self._session_id = result.session_id
        self._revision = result.revision
        response = result.response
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
        elif response.status is FleetOpsResponseStatus.NEEDS_APPROVAL:
            assert response.approval_request is not None
            self._pending_approval = response.approval_request
            message = render_action_plan(
                response.approval_request.plan,
                response.approval_request.subject,
            )
        elif response.status is FleetOpsResponseStatus.NEEDS_PLAN_APPROVAL:
            assert response.task_plan is not None
            self._pending_task_plan = response.task_plan
            message = json.dumps(
                response.task_plan.model_dump(mode="json"),
                ensure_ascii=False,
                indent=2,
            )
        else:
            assert response.answer is not None
            message = response.answer
        self._history.append(ConversationEntry("FleetOps", message))
        if self._io.streamed_text(result.run_id) != message:
            self._io.line(f"FleetOps> {message}")
        if response.change_ledger.changes:
            self._io.line(
                "FleetOps> Change Ledger："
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
                )
            )
        if response.status is FleetOpsResponseStatus.UNABLE_TO_COMPLETE:
            assert response.termination is not None
            self._io.line(
                "FleetOps> 安全终止详情："
                f"error={response.error_code} | run={result.run_id} | "
                f"session={result.session_id}/{result.revision} | "
                f"action_plan={response.termination.action_plan_created} | "
                f"remote_write={response.termination.remote_write_state.value} | "
                f"transcript={self._io.transcript_path or 'unavailable'}"
            )

    def _show_help(self) -> None:
        self._io.line("/history  打印本 Session 的用户可见对话历史")
        self._io.line("/cancel  取消当前 Run")
        self._io.line("/queue   查看尚未提交的本地队列")
        self._io.line("/drop <n>  删除第 n 个队列项")
        self._io.line("/session  打印当前 Session 的安全元数据")
        self._io.line("/sessions  列出可恢复的持久 Session")
        self._io.line("/resume <session-id>  恢复已有 Session 与等待页面")
        self._io.line("/storage  查看当前 Session 的关联记录与 Artifact 占用")
        self._io.line("/export <path>  导出 Session 快照与 Artifact")
        self._io.line("/cleanup  预览并请求清理当前 Session 的全部关联数据")
        self._io.line("/approve  批准当前展示的精确 ActionPlan")
        self._io.line("/deny     拒绝当前展示的精确 ActionPlan")
        self._io.line("/approve-step <n>  批准第 n 个待审批步骤")
        self._io.line("/reject-step <n>   拒绝第 n 个待审批步骤")
        self._io.line("/workspace [path]  查看或切换当前工作区")
        self._io.line("/mode [default|full-auto]  查看或切换 Session 模式")
        self._io.line("/machines  查看可选机器的非敏感摘要")
        self._io.line("/scope [id1,id2|clear]  查看或替换当前 Session 机器范围")
        self._io.line("/approve-plan  批准当前 TaskPlan")
        self._io.line("/discuss-plan  退回讨论并修订 TaskPlan")
        self._io.line("/reject-plan   拒绝 TaskPlan 并关闭 Session")
        self._io.line("/back     关闭当前 Session 并返回主菜单")
        self._io.line("/quit     关闭当前 Session 并退出 Console")
    async def _handle_workspace(self, user_input: str) -> None:
        parts = user_input.split(maxsplit=1)
        if len(parts) == 1:
            ws = self._workspace_root or "not set"
            self._io.line(f"FleetOps> Current workspace: {ws}")
            return
        path = parts[1].strip()
        if not os.path.isabs(path):
            self._io.line("FleetOps> Workspace path must be absolute.")
            return
        if not os.path.isdir(path):
            self._io.line(f"FleetOps> Directory does not exist: {path}")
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
        self._io.line(f"FleetOps> Workspace set to {resolved}")
        self._io.event("workspace_changed", {"workspace_root": resolved})

    async def _handle_mode(self, user_input: str) -> None:
        parts = user_input.split(maxsplit=1)
        if len(parts) == 1:
            self._io.line(f"FleetOps> Current mode: {self._mode.value}")
            return
        aliases = {
            "default": SessionMode.APPROVAL_REQUIRED,
            "full-auto": SessionMode.FULL_AUTO,
        }
        mode = aliases.get(parts[1].strip().lower())
        if mode is None:
            self._io.line("FleetOps> Mode must be default or full-auto.")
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
        self._io.line(f"FleetOps> Mode set to {mode.value}")

    def _show_machines(self) -> None:
        self._io.heading("可用机器")
        self._io.json_value(list(self._application.sessions.list_machines()))

    async def _handle_scope(self, user_input: str) -> None:
        parts = user_input.split(maxsplit=1)
        if len(parts) == 1:
            value = ", ".join(self._machine_scope) or "empty"
            self._io.line(f"FleetOps> Current machine scope: {value}")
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
            self._io.line(
                "FleetOps> Unknown machine IDs: " + ", ".join(unknown)
            )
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
        self._io.line(f"FleetOps> Machine scope set to: {value}")

    async def _handle_approve_step(self, user_input: str) -> None:
        await self._handle_step_decision(user_input, approved=True)

    async def _handle_reject_step(self, user_input: str) -> None:
        await self._handle_step_decision(user_input, approved=False)

    async def _handle_step_decision(
        self, user_input: str, *, approved: bool
    ) -> None:
        if self._pending_approval is None:
            self._io.line("FleetOps> 当前没有等待审批的计划。")
            return
        parts = user_input.split()
        if len(parts) != 2 or not parts[1].isdigit():
            self._io.line("FleetOps> 请输入有效的步骤序号，例如 /approve-step 1。")
            return
        index = int(parts[1]) - 1
        subject = self._pending_approval.subject
        if not isinstance(subject, RemoteActionPlanSubject):
            self._io.line("FleetOps> 本地命令按整次调用审批，不支持逐步骤决定。")
            return
        approvals = subject.step_approvals
        if index < 0 or index >= len(approvals):
            self._io.line("FleetOps> 步骤序号超出范围。")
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
        message = render_action_plan(
            update.approval_request.plan,
            update.approval_request.subject,
        )
        self._history.append(ConversationEntry("You", user_input))
        self._history.append(ConversationEntry("FleetOps", message))
        self._io.line(f"FleetOps> {message}")

    def _show_history(self) -> None:
        self._io.heading("当前对话历史")
        if not self._history:
            self._io.line("尚无对话历史。")
            return
        for index, entry in enumerate(self._history, start=1):
            self._io.line(f"[{index}] {entry.role}> {entry.content}")

    async def _show_session(self) -> None:
        if self._session_id is None:
            self._io.line("FleetOps> 尚未创建 Session，请先输入一个问题。")
            return
        metadata = await self._application.sessions.get_session(
            session_id=self._session_id,
            actor_id=self._actor_id,
        )
        self._io.heading("当前 Session")
        self._io.json_value(metadata.model_dump(mode="json"))

    async def _list_sessions(self) -> None:
        sessions = await self._application.sessions.list_sessions(
            actor_id=self._actor_id
        )
        self._io.heading("持久 Session")
        self._io.json_value(
            [item.model_dump(mode="json") for item in sessions]
        )

    async def _resume_session(self, user_input: str) -> None:
        parts = user_input.split(maxsplit=1)
        if len(parts) != 2 or not parts[1].strip():
            self._io.line("FleetOps> 请提供 Session ID。")
            return
        resumed = await self._application.sessions.resume_session(
            session_id=parts[1].strip(), actor_id=self._actor_id
        )
        metadata = resumed.metadata
        self._session_id = metadata.session_id
        self._revision = metadata.revision
        self._workspace_root = metadata.workspace_root or ""
        self._machine_scope = metadata.machine_scope
        self._mode = SessionMode(metadata.mode)
        self._pending_task_plan = resumed.task_plan
        self._pending_approval = resumed.approval_request
        self._io.line(
            f"FleetOps> Session 已恢复：{metadata.session_id} "
            f"phase={metadata.phase} revision={metadata.revision}"
        )
        if resumed.task_plan is not None:
            self._io.line(
                "FleetOps> "
                + json.dumps(
                    resumed.task_plan.model_dump(mode="json"),
                    ensure_ascii=False,
                    indent=2,
                )
            )
        if resumed.approval_request is not None:
            self._io.line(
                "FleetOps> "
                + render_action_plan(
                    resumed.approval_request.plan,
                    resumed.approval_request.subject,
                )
            )

    async def _show_storage(self) -> None:
        if self._session_id is None:
            self._io.line("FleetOps> 尚未创建 Session，请先输入一个问题。")
            return
        usage = await self._application.sessions.get_storage_usage(
            session_id=self._session_id, actor_id=self._actor_id
        )
        self._io.heading("Session 数据占用")
        self._io.json_value(asdict(usage))

    async def _export_session(self, user_input: str) -> None:
        if self._session_id is None:
            self._io.line("FleetOps> 尚未创建 Session，请先输入一个问题。")
            return
        parts = user_input.split(maxsplit=1)
        if len(parts) != 2:
            self._io.line("FleetOps> 请提供导出目录，例如 /export D:\\exports。")
            return
        destination = Path(parts[1]).expanduser()
        if not destination.is_absolute():
            self._io.line("FleetOps> 导出目录必须是绝对路径。")
            return
        manifest = await self._application.sessions.export_session(
            session_id=self._session_id,
            actor_id=self._actor_id,
            destination=destination,
        )
        self._io.line(f"FleetOps> Session 已导出：{manifest}")

    async def _prepare_cleanup(self) -> None:
        if self._session_id is None:
            self._io.line("FleetOps> 尚未创建 Session，请先输入一个问题。")
            return
        usage = await self._application.sessions.get_storage_usage(
            session_id=self._session_id, actor_id=self._actor_id
        )
        self._io.heading("Session 清理范围")
        self._io.json_value(asdict(usage))
        self._cleanup_confirmation = True
        self._io.line(
            "FleetOps> 此操作会删除消息、Run、计划、授权、ToolCall 和 Artifact。"
        )
        self._io.line(
            f"FleetOps> 确认请输 /cleanup-confirm {self._session_id}"
        )

    async def _confirm_cleanup(self, user_input: str) -> None:
        parts = user_input.split()
        if (
            not self._cleanup_confirmation
            or self._session_id is None
            or len(parts) != 2
            or parts[1] != self._session_id
        ):
            self._io.line("FleetOps> 清理确认无效，请先输入 /cleanup 查看范围。")
            return
        assert self._revision is not None
        removed = await self._application.sessions.cleanup_session_data(
            session_id=self._session_id,
            actor_id=self._actor_id,
            expected_revision=self._revision,
        )
        self._io.line(
            "FleetOps> Session 数据已清理："
            f"messages={removed.message_count}, artifacts={removed.artifact_count}, "
            f"bytes={removed.artifact_bytes}"
        )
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
