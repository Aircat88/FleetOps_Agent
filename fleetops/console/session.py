"""One formal in-memory Session used by the FleetOps Operator Console."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
import os

from fleetops.agents.fleetops.schemas import FleetOpsResponseStatus
from fleetops.agents.fleetops.session_schemas import SessionServiceError, SessionTurnResult
from fleetops.application.services.action_plan_service import (
    ApprovalRequest,
    RemoteActionPlanSubject,
)
from fleetops.bootstrap.application import FleetOpsApplication
from fleetops.console.display import ConsoleIO, render_action_plan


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
        self._history: list[ConversationEntry] = []
        self._workspace_root = str(
            getattr(application, "default_workspace_root", "")
        )

    async def run(self) -> ConsoleExit:
        self._io.heading("FleetOps Operator Console")
        self._io.line(
            "输入问题开始对话；/help 查看命令；/back 返回菜单；/quit 退出。"
        )
        try:
            while True:
                try:
                    ws_label = f"[workspace: {self._workspace_root}] " if self._workspace_root else ""
                    user_input = (await self._io.read(f"FleetOps> {ws_label}You> ")).strip()
                except EOFError:
                    return ConsoleExit.PROGRAM
                if not user_input:
                    continue
                if user_input in {"/quit", "/exit", "quit", "exit"}:
                    return ConsoleExit.PROGRAM
                if user_input == "/back":
                    return ConsoleExit.MENU
                if user_input == "/help":
                    self._show_help()
                    continue
                if user_input.startswith("/workspace"):
                    await self._handle_workspace(user_input)
                    continue
                if user_input.startswith("/approve-step"):
                    await self._handle_approve_step(user_input)
                    continue
                if user_input.startswith("/reject-step"):
                    await self._handle_reject_step(user_input)
                    continue
                if user_input == "/history":
                    self._show_history()
                    continue
                if user_input == "/session":
                    await self._show_session()
                    continue
                if user_input == "/approve":
                    await self._approve()
                    continue
                if user_input == "/deny":
                    await self._deny()
                    continue
                if self._pending_approval is not None:
                    self._io.line(
                        "FleetOps> 当前精确计划正在等待决定，请输入 /approve 或 /deny。"
                    )
                    continue
                await self._submit(user_input)
        finally:
            await self._close()

    async def _submit(self, user_input: str) -> None:
        self._history.append(ConversationEntry("You", user_input))
        if self._session_id is None:
            result = await self._application.sessions.start_session(
                query=user_input,
                environment_id=self._environment_id,
                actor_id=self._actor_id,
                workspace_root=self._workspace_root or None,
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
            assert response.user_input_request is not None
            message = response.user_input_request.question
        elif response.status is FleetOpsResponseStatus.NEEDS_APPROVAL:
            assert response.approval_request is not None
            self._pending_approval = response.approval_request
            message = render_action_plan(
                response.approval_request.plan,
                response.approval_request.subject,
            )
        else:
            assert response.answer is not None
            message = response.answer
        self._history.append(ConversationEntry("FleetOps", message))
        self._io.line(f"FleetOps> {message}")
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
        self._io.line("/session  打印当前 Session 的安全元数据")
        self._io.line("/approve  批准当前展示的精确 ActionPlan")
        self._io.line("/deny     拒绝当前展示的精确 ActionPlan")
        self._io.line("/approve-step <n>  批准第 n 个待审批步骤")
        self._io.line("/reject-step <n>   拒绝第 n 个待审批步骤")
        self._io.line("/workspace [path]  查看或切换当前工作区")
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
