"""Terminal rendering and observability for the FleetOps Operator Console."""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Awaitable
from typing import Callable, TextIO

from fleetops.agent_runtime.events import RuntimeEvent
from fleetops.application.services.action_plan_service import (
    ActionPlan,
    ApprovalSubject,
    LocalCallApprovalSubject,
    RemoteActionPlanSubject,
)
from fleetops.bootstrap.application import FleetOpsApplication
from fleetops.interfaces.events import (
    ActionProgress,
    CapabilityCompleted,
    ProductEvent,
    ProgressUpdated,
    RetryWaitStarted,
    TurnCompleted,
    TextDelta,
    ToolInputStatus,
    UserInputRequested,
)
from fleetops.llm.client import LLMClient
from fleetops.llm.collector import LLMStreamCollector, collect_stream
from fleetops.llm.events import LLMStreamEvent
from fleetops.llm.types import LLMRequest, LLMResponse, ModelCapabilities
from fleetops.console.transcript import SessionTranscript
from fleetops.tools.builtin.linux_execute_controlled_commands import (
    ControlledCommandSpec,
)


class ConsoleIO:
    def __init__(
        self,
        stream: TextIO = sys.stdout,
        *,
        input_fn: Callable[[str], str] | None = None,
        transcript: SessionTranscript | None = None,
        async_input_fn: Callable[[str], Awaitable[str]] | None = None,
        cancel_handler_setter: Callable[
            [Callable[[], Awaitable[None]]], None
        ]
        | None = None,
    ) -> None:
        self.stream = stream
        self._input = input if input_fn is None else input_fn
        self._transcript = transcript
        self._async_input = async_input_fn
        self._cancel_handler_setter = cancel_handler_setter
        self._latest_llm_text: dict[str, str] = {}

    @property
    def transcript_path(self) -> str | None:
        return str(self._transcript.path) if self._transcript is not None else None

    async def read(self, prompt: str) -> str:
        value = (
            await self._async_input(prompt)
            if self._async_input is not None
            else await asyncio.to_thread(self._input, prompt)
        )
        self.event("console_input", {"prompt": prompt, "value": value})
        return value

    def set_cancel_handler(
        self, handler: Callable[[], Awaitable[None]]
    ) -> None:
        if self._cancel_handler_setter is not None:
            self._cancel_handler_setter(handler)

    def start_llm_text(self, run_id: str) -> None:
        self._latest_llm_text[run_id] = ""

    def append_llm_text(self, run_id: str, value: str) -> bool:
        first = not self._latest_llm_text.get(run_id)
        self._latest_llm_text[run_id] = self._latest_llm_text.get(run_id, "") + value
        return first

    def streamed_text(self, run_id: str) -> str:
        return self._latest_llm_text.get(run_id, "")

    def line(self, value: str = "") -> None:
        print(self._display_text(value), file=self.stream, flush=True)
        self.event("console_output", {"value": value})

    def write(self, value: str) -> None:
        print(self._display_text(value), file=self.stream, end="", flush=True)
        self.event("console_output_delta", {"value": value})

    def _display_text(self, value: str) -> str:
        encoding = getattr(self.stream, "encoding", None)
        if not encoding:
            return value
        try:
            value.encode(encoding)
        except UnicodeEncodeError:
            return value.encode(encoding, errors="replace").decode(encoding)
        return value

    def event(self, event: str, data: dict[str, object]) -> None:
        if self._transcript is not None:
            self._transcript.record(event, data)

    def heading(self, title: str) -> None:
        self.line(f"\n{'=' * 18} {title} {'=' * 18}")

    def json_value(self, value: object) -> None:
        self.line(json.dumps(value, ensure_ascii=False, indent=2, default=str))


class ConsoleTracePrinter:
    """Persist every model boundary and optionally render it in debug mode."""

    def __init__(
        self,
        io: ConsoleIO,
        *,
        debug: bool,
        transcript: SessionTranscript | None = None,
    ) -> None:
        self._io = io
        self._transcript = transcript
        self.debug = debug
        self._llm_call = 0
        self._system_printed = False

    def show_tool_specs(self, application: FleetOpsApplication) -> None:
        specs = application.runtime.registry.get_llm_specs(
            application.runtime.toolset.names
        )
        values = [spec.model_dump(mode="json") for spec in specs]
        if self._transcript is not None:
            self._transcript.record("llm_tool_specs", {"tools": values})
        if self.debug:
            self._io.heading("本次 Session 对模型可见的 Tool Specs")
            self._io.json_value(values)

    def observe_request(self, request: LLMRequest) -> None:
        self._llm_call += 1
        value = request.model_dump(mode="json")
        if self._transcript is not None:
            self._transcript.record(
                "llm_request",
                {"llm_call": self._llm_call, "request": value},
            )
        if not self.debug:
            return
        self._io.heading(f"LLM REQUEST #{self._llm_call}")
        if not self._system_printed:
            system_messages = [
                message.model_dump(mode="json")
                for message in request.messages
                if message.role.value == "system"
            ]
            self._io.line("System messages:")
            self._io.json_value(system_messages)
            self._system_printed = True
        self._io.line(
            f"request metadata: tool_choice={request.tool_choice}, "
            f"temperature={request.temperature}, visible_tools={len(request.tools)}"
        )
        self._io.line("messages:")
        self._io.json_value(
            [message.model_dump(mode="json") for message in request.messages]
        )

    def observe_response(self, response: LLMResponse) -> None:
        value = response.model_dump(mode="json")
        if self._transcript is not None:
            self._transcript.record(
                "llm_response",
                {"llm_call": self._llm_call, "response": value},
            )
        if self.debug:
            self._io.heading(f"LLM RESPONSE #{self._llm_call}")
            self._io.json_value(value)

    def observe_error(self, exc: BaseException) -> None:
        if self._transcript is not None:
            self._transcript.record(
                "llm_error",
                {
                    "llm_call": self._llm_call,
                    "error_type": type(exc).__name__,
                    "message": str(exc),
                },
            )


class ObservedLLM:
    def __init__(self, inner: LLMClient, trace: ConsoleTracePrinter) -> None:
        self._inner = inner
        self._trace = trace

    @property
    def model_id(self) -> str:
        return self._inner.model_id

    @property
    def capabilities(self) -> ModelCapabilities:
        return self._inner.capabilities

    async def stream(self, request: LLMRequest):
        self._trace.observe_request(request)
        collector = LLMStreamCollector()
        try:
            async for event in self._inner.stream(request):
                collector.accept(event)
                yield event
        except asyncio.CancelledError as exc:
            self._trace.observe_error(exc)
            raise
        except Exception as exc:
            self._trace.observe_error(exc)
            raise
        self._trace.observe_response(collector.finish())

    async def generate(self, request: LLMRequest) -> LLMResponse:
        return await collect_stream(self.stream(request))


class ConsoleRuntimeEventSink:
    def __init__(
        self,
        io: ConsoleIO,
        *,
        debug: bool,
        transcript: SessionTranscript | None = None,
    ) -> None:
        self._io = io
        self._debug = debug
        self._transcript = transcript

    async def emit(self, event: RuntimeEvent) -> None:
        value = event.to_dict()
        if self._transcript is not None:
            self._transcript.record("runtime_event", {"event": value})
        if self._debug:
            self._io.heading(f"RUNTIME EVENT #{event.sequence}: {event.type.value}")
            self._io.json_value(value)


class ConsoleProductEventSink:
    def __init__(
        self,
        io: ConsoleIO,
        *,
        transcript: SessionTranscript | None = None,
    ) -> None:
        self._io = io
        self._transcript = transcript

    async def emit(self, event: ProductEvent) -> None:
        if self._transcript is not None:
            self._transcript.record("product_event", {"event": event.to_dict()})
        if isinstance(event, ProgressUpdated):
            if event.stage == "model":
                self._io.start_llm_text(event.run_id)
            if event.stage == "capability" and event.capability_name:
                self._io.line(
                    f"FleetOps> tool: {event.capability_name} [running]"
                )
            else:
                suffix = f"：{event.capability_name}" if event.capability_name else ""
                self._io.line(f"FleetOps> {event.message}{suffix}…")
        elif isinstance(event, TextDelta):
            if self._io.append_llm_text(event.run_id, event.text):
                self._io.write("FleetOps> ")
            self._io.write(event.text)
        elif isinstance(event, ToolInputStatus):
            if event.status == "collecting":
                self._io.line(
                    f"\nFleetOps> tool: {event.tool_name or event.call_id} [preparing]"
                )
        elif isinstance(event, TurnCompleted):
            if self._io.streamed_text(event.run_id):
                self._io.line()
            self._io.line(f"FleetOps> {event.status}")
        elif isinstance(event, RetryWaitStarted):
            self._io.line(
                f"FleetOps> 模型暂时不可用，{event.delay_seconds:g} 秒后重试"
                f"（第 {event.retry_number} 次）…"
            )
        elif isinstance(event, UserInputRequested):
            self._io.line("FleetOps> 需要用户补充信息。")
        elif isinstance(event, ActionProgress):
            location = " / ".join(
                value
                for value in (event.batch_id, event.target_id, event.step_id)
                if value
            )
            suffix = f" ({location})" if location else ""
            if event.kind == "action_execution_started":
                self._io.line(f"FleetOps> 已授权计划开始执行：{event.plan_id}")
            elif event.kind == "action_step_started":
                action = "验证" if event.stage == "verification" else "写入"
                self._io.line(f"FleetOps> 正在{action}{suffix}…")
            elif event.kind == "action_verification_completed":
                state = "通过" if event.assertion_passed else "失败"
                self._io.line(f"FleetOps> 验证{state}{suffix}")
            elif event.kind == "action_execution_stopped":
                self._io.line(
                    f"FleetOps> 执行已停止：{event.error_code or '受控停止'}"
                )
            elif event.kind == "action_step_completed":
                self._io.line(f"FleetOps> 写入步骤完成{suffix}")
        elif isinstance(event, CapabilityCompleted):
            self._io.line(
                f"FleetOps> tool: {event.capability_name} [{event.status}]"
            )
            if event.evidence_refs:
                self._io.line(
                    f"FleetOps> Evidence：{', '.join(event.evidence_refs)}"
                )


def render_action_plan(
    plan: ActionPlan,
    subject: ApprovalSubject | None = None,
) -> str:
    """Render a local call or remote step plan from its typed subject."""

    value = plan.validated_arguments
    current_subject = subject or plan.subject
    lines = [
        f"目标：{value.get('goal', value.get('summary', '受控变更'))}",
        f"服务：{plan.environment_id}/{value.get('service_id', 'unknown')}",
        f"范围：{'、'.join(plan.target_ids)}",
        f"预计影响：{value.get('expected_impact', '')}",
        "",
    ]
    if isinstance(current_subject, LocalCallApprovalSubject):
        execution = current_subject.execution
        effects = "、".join(sorted(effect.value for effect in execution.analysis.effects))
        lines.extend(
            (
                "审批粒度：整次本地调用",
                f"  命令：{execution.original_command}",
                f"  工作目录：{execution.canonical_cwd}",
                f"  识别影响：{effects}",
                f"  execution_digest: {current_subject.execution_digest}",
                f"计划有效期：{plan.expires_at.isoformat()}",
                f"plan_id: {plan.plan_id}",
                f"hash: {plan.action_plan_hash}",
                "输入 /approve 批准整次调用，或 /deny 拒绝",
            )
        )
        return "\n".join(lines)

    assert isinstance(current_subject, RemoteActionPlanSubject)
    write_directories = {
        clause.get("step_id"): clause.get("working_directory")
        for clause in plan.permission_snapshot.get("clauses", [])
        if clause.get("stage") == "write"
    }
    approval_map = {
        sa.step_id: sa for sa in current_subject.step_approvals
    }
    step_index = 0
    approved_count = 0
    pending_count = 0
    rejected_count = 0
    for b_idx, batch in enumerate(value.get("batches", []), start=1):
        label = "（canary）" if b_idx == 1 else ""
        lines.append(f"批次 {b_idx}{label}：{batch.get('batch_id', '')}")
        for target_id in batch.get("target_ids", []):
            lines.append(f"  target: {target_id}")
            for step in batch.get("write_steps", []):
                if step.get("target_id") != target_id:
                    continue
                step_index += 1
                sid = str(step.get("step_id", step_index))
                sa = approval_map.get(sid)
                status_label = _step_approval_label(sa)
                if sa and sa.approval.value == "approved":
                    approved_count += 1
                elif sa and sa.approval.value == "rejected":
                    rejected_count += 1
                else:
                    pending_count += 1
                command = ControlledCommandSpec.model_validate(step.get("command", {}))
                lines.append(f"  [{step_index}] {command.canonical_text}")
                lines.append(f"       cwd: {write_directories.get(step.get('step_id'), '')} | timeout: {step.get('timeout_seconds')}s {status_label}")
            for step in batch.get("verification_steps", []):
                if step.get("target_id") != target_id:
                    continue
                if step.get("kind") == "step_result":
                    verification = {
                        "source_step_id": step.get("source_step_id"),
                        "assertion": step.get("assertion", {}),
                    }
                else:
                    verification = {
                        "argv": step.get("argv", []),
                        "assertion": step.get("assertion", {}),
                    }
                lines.append(
                    "  verify: "
                    + json.dumps(
                        verification,
                        ensure_ascii=False, separators=(",", ":"),
                    )
                )
        lines.append("")
    lines.extend(
        (
            f"已批准: {approved_count}  待审批: {pending_count}  被拒绝: {rejected_count}",
            f"计划有效期：{plan.expires_at.isoformat()}",
            f"plan_id: {plan.plan_id}",
            f"hash: {plan.action_plan_hash}",
        )
    )
    if pending_count > 0:
        lines.append("逐条决定后输入 /approve 执行已批准步骤，或 /deny 拒绝整份计划")
    else:
        lines.append("输入 /approve 批准此精确计划，或 /deny 拒绝")
    return "\n".join(lines)


def _step_approval_label(sa: object | None) -> str:
    if sa is None:
        return "[Pending]"
    status = getattr(sa, "approval", None)
    if status is None:
        return "[Pending]"
    labels = {"approved": "[Approved]", "rejected": "[Rejected]"}
    return labels.get(str(status.value), "[Pending]")
