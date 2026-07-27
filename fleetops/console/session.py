"""One formal in-memory Session used by the FleetOps Operator Console."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from fleetops.agents.fleetops.schemas import FleetOpsResponseStatus
from fleetops.agents.fleetops.session_schemas import SessionServiceError, SessionTurnResult
from fleetops.application.services.action_plan_service import ApprovalRequest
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

    async def run(self) -> ConsoleExit:
        self._io.heading("FleetOps Operator Console")
        self._io.line(
            "输入问题开始对话；/help 查看命令；/back 返回菜单；/quit 退出。"
        )
        try:
            while True:
                try:
                    user_input = (await self._io.read("You> ")).strip()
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
            message = render_action_plan(response.approval_request.plan)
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
        self._io.line("/back     关闭当前 Session 并返回主菜单")
        self._io.line("/quit     关闭当前 Session 并退出 Console")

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
