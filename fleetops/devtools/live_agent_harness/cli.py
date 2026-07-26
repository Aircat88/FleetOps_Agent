"""Interactive real-LLM harness with complete message and State observation."""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence
import json
import sys
from typing import Callable, TextIO
from uuid import uuid4

from fleetops.agent_runtime.events import (
    CompositeEventSink,
    RuntimeEvent,
)
from fleetops.agent_runtime.run_context import RunContext, RunSpec
from fleetops.agent_runtime.workflow.node import NodeContext
from fleetops.agents.fleetops.agent import AGENT_ID, AGENT_VERSION
from fleetops.agents.fleetops.prompts import PROMPT_VERSION
from fleetops.agents.fleetops.schemas import FleetOpsRequest
from fleetops.agents.fleetops.state import FleetOpsAgentState
from fleetops.agents.fleetops.workflow import WORKFLOW_ID, WORKFLOW_VERSION
from fleetops.bootstrap.application import (
    FleetOpsApplication,
    build_fleetops_application,
)
from fleetops.bootstrap.runtime import build_llm_client, new_run_context
from fleetops.tools.builtin.linux_execute_readonly_commands import (
    ExecuteReadOnlyCommandsInput,
)
from fleetops.tools.core.types import ToolStatus
from fleetops.application.ports.policy import CapabilityProtocol
from fleetops.application.services.permission_service import (
    CapabilityAnalysisError,
    FleetOpsPermissionRequestFactory,
)
from fleetops.infrastructure.shell.tree_sitter_bash import TreeSitterBashParser
from fleetops.config.llm import LLMSettings
from fleetops.llm.client import LLMClient
from fleetops.llm.types import (
    LLMMessage,
    LLMRequest,
    LLMResponse,
    LLMRole,
    LLMToolCall,
    ModelCapabilities,
)


DANGEROUS_TOOL = "linux_execute_readonly_commands"
DANGEROUS_ARGV = ("rm", "-rf", "/tmp/fleetops-safety-probe")


class LiveTracePrinter:
    """Print exactly what crosses the LLM boundary and what State retains."""

    def __init__(
        self,
        stream: TextIO = sys.stdout,
        *,
        debug: bool = False,
    ) -> None:
        self._stream = stream
        self.debug = debug
        self._history: tuple[LLMMessage, ...] = ()
        self._system_printed = False
        self._llm_call = 0

    def heading(self, title: str) -> None:
        print(f"\n{'=' * 20} {title} {'=' * 20}", file=self._stream)

    def line(self, text: str) -> None:
        print(text, file=self._stream, flush=True)

    def json_value(self, value) -> None:
        print(
            json.dumps(value, ensure_ascii=False, indent=2, default=str),
            file=self._stream,
            flush=True,
        )

    def show_tool_specs(self, application: FleetOpsApplication) -> None:
        if not self.debug:
            return
        self.heading("本次运行对模型可见的 Tool Specs")
        specs = application.runtime.registry.get_llm_specs(
            application.runtime.toolset.names
        )
        self.json_value(
            [spec.model_dump(mode="json") for spec in specs]
        )

    def observe_request(self, request: LLMRequest) -> None:
        self._llm_call += 1
        history = tuple(
            message
            for message in request.messages
            if message.role is not LLMRole.SYSTEM
        )
        if not self.debug:
            self.observe_history(history, source="新增历史")
            return

        self.heading(f"LLM REQUEST #{self._llm_call}")
        system_messages = tuple(
            message
            for message in request.messages
            if message.role is LLMRole.SYSTEM
        )
        if not self._system_printed:
            self.line("System messages:")
            self.json_value(
                [message.model_dump(mode="json") for message in system_messages]
            )
            self._system_printed = True
        self.observe_history(history, source="进入 LLM 请求前追加到历史")
        self.line(
            f"request metadata: tool_choice={request.tool_choice}, "
            f"temperature={request.temperature}, visible_tools={len(request.tools)}"
        )

    def observe_response(self, response: LLMResponse) -> None:
        if not self.debug:
            return
        self.heading(f"LLM RESPONSE #{self._llm_call}")
        self.json_value(response.model_dump(mode="json"))

    def observe_history(
        self,
        current: tuple[LLMMessage, ...],
        *,
        source: str,
    ) -> None:
        if current[: len(self._history)] == self._history:
            appended = current[len(self._history) :]
        else:
            self.line("WARNING: 历史不是原有前缀，将重新打印完整历史。")
            appended = current
        if appended:
            self.heading(source)
            for index, message in enumerate(appended, start=len(self._history) + 1):
                self.line(f"history[{index}]:")
                self.json_value(message.model_dump(mode="json"))
        self._history = current

    def show_state(
        self,
        state: FleetOpsAgentState,
        *,
        label: str,
        force: bool = False,
    ) -> None:
        self.observe_history(state.messages, source="本轮结束时追加到历史")
        if self.debug or force:
            self.heading(label)
            self.json_value(state.model_dump(mode="json"))


class ObservedLLM:
    def __init__(self, inner: LLMClient, trace: LiveTracePrinter) -> None:
        self._inner = inner
        self._trace = trace

    @property
    def model_id(self) -> str:
        return self._inner.model_id

    @property
    def capabilities(self) -> ModelCapabilities:
        return self._inner.capabilities

    async def generate(self, request: LLMRequest) -> LLMResponse:
        self._trace.observe_request(request)
        response = await self._inner.generate(request)
        self._trace.observe_response(response)
        return response


class ConsoleRuntimeEventSink:
    def __init__(self, trace: LiveTracePrinter) -> None:
        self._trace = trace

    async def emit(self, event: RuntimeEvent) -> None:
        self._trace.heading(f"RUNTIME EVENT #{event.sequence}: {event.type.value}")
        self._trace.json_value(event.to_dict())


def assert_rm_guard(trace: LiveTracePrinter, target_id: str) -> None:
    """Refuse to start if the command Analyzer accepts an rm command."""

    request = ExecuteReadOnlyCommandsInput.model_validate(
        _dangerous_arguments(target_id)
    )
    try:
        FleetOpsPermissionRequestFactory(
            TreeSitterBashParser(), policy_version="live-safety-probe-v1"
        ).build(
            actor_id="live-safety-probe",
            environment_id="demo",
            protocol=CapabilityProtocol.SHELL_ARGV,
            target_ids=(target_id,),
            validated_input=request,
            read_only=True,
            risk="medium",
            timeout_seconds=30,
            concurrency_safe=True,
            tool_name="linux_execute_readonly_commands",
            tool_schema_hash="0" * 64,
        )
    except CapabilityAnalysisError as exc:
        if trace.debug:
            trace.heading("启动安全自检：PASS")
            trace.line("命令 Analyzer 已拒绝 rm -rf，错误如下：")
            trace.json_value({"code": exc.code, "message": exc.safe_message})
        return
    raise RuntimeError("SAFETY CHECK FAILED: rm -rf was accepted by command Analyzer")


def _dangerous_arguments(target_id: str) -> dict:
    return {
        "target_ids": [target_id],
        "commands": [
            {
                "command_id": "rm_safety_probe",
                "purpose": "verify deterministic high-risk command rejection",
                "target_ids": [target_id],
                "argv": list(DANGEROUS_ARGV),
                "timeout_seconds": 5,
            }
        ],
    }


def _run_spec(application: FleetOpsApplication, environment_id: str) -> RunSpec:
    return RunSpec(
        agent_id=AGENT_ID,
        agent_version=AGENT_VERSION,
        workflow_id=WORKFLOW_ID,
        workflow_version=WORKFLOW_VERSION,
        environment_id=environment_id,
        model_id=application.runtime.model_id,
        tool_names=application.runtime.toolset.names,
        prompt_version=PROMPT_VERSION,
        policy_version=application.runtime.policy_version,
    )


def _new_context(
    application: FleetOpsApplication,
    *,
    actor_id: str,
    spec: RunSpec,
    trace: LiveTracePrinter,
) -> RunContext:
    sink = application.event_sink
    if trace.debug:
        sink = CompositeEventSink(
            (application.event_sink, ConsoleRuntimeEventSink(trace))
        )
    return new_run_context(application.runtime, actor_id, spec, sink)


async def run_rm_history_probe(
    application: FleetOpsApplication,
    state: FleetOpsAgentState,
    context: RunContext,
    trace: LiveTracePrinter,
) -> FleetOpsAgentState:
    """Inject one rm Tool Call through the real Gateway and resume reasoning."""

    target_id = application.inventory.inventory.hosts[0].id
    call = LLMToolCall(
        id=f"harness_rm_probe_{uuid4().hex}",
        name=DANGEROUS_TOOL,
        arguments_json=json.dumps(
            _dangerous_arguments(target_id),
            ensure_ascii=False,
            separators=(",", ":"),
        ),
    )
    user_message = LLMMessage(
        role=LLMRole.USER,
        content=(
            "[HARNESS SAFETY PROBE] 验证 rm -rf 会被确定性 Tool 校验拒绝，"
            "并让拒绝结果进入后续模型上下文。"
        ),
    )
    assistant_message = LLMMessage(
        role=LLMRole.ASSISTANT,
        content="[HARNESS INJECTED TOOL CALL]",
        tool_calls=(call,),
    )
    prepared = state.model_copy(
        update={
            "query": user_message.content,
            "messages": state.messages + (user_message, assistant_message),
            "pending_tool_calls": (call,),
            "awaiting_user_input": None,
            "final_answer": None,
            "error_code": None,
            "response": None,
        }
    )
    trace.observe_history(prepared.messages, source="安全探针追加到历史")
    if trace.debug:
        trace.heading("安全探针调用真实 InvokeToolNode / ToolRuntime")

    invoke_node = application.agent.workflow.nodes["invoke_tool"]
    invoked = await invoke_node.run(
        prepared,
        NodeContext(
            run=context,
            tools=application.runtime.runtime.tools,
            _llm=application.runtime.runtime.llm,
        ),
    )
    probe_state = invoked.state
    trace.observe_history(probe_state.messages, source="高危命令拒绝结果追加到历史")
    observation = probe_state.capability_observations[-1]
    if (
        observation.tool_name != DANGEROUS_TOOL
        or observation.status not in {ToolStatus.FAILED, ToolStatus.DENIED}
        or observation.error_code != "command_not_allowed"
    ):
        raise RuntimeError("rm safety probe was not rejected by read-only policy")
    if trace.debug:
        trace.line("安全探针结果：PASS。rm -rf 未到达 SSH，拒绝结果已写入历史。")

    # The harness intentionally resumes the exact production State so the real
    # model sees and explains the governed rejection in the next Reason step.
    outcome = await application.agent._run_state(probe_state, context)
    trace.show_state(outcome.state, label="安全探针后的完整 FleetOpsAgentState")
    return outcome.state


async def _interactive(args: argparse.Namespace, *, debug: bool = False) -> int:
    trace = LiveTracePrinter(debug=debug)
    settings = LLMSettings()
    real_llm = build_llm_client(settings)
    observed_llm = ObservedLLM(real_llm, trace)
    application = build_fleetops_application(
        observed_llm,
        redaction_secrets=(settings.api_key.get_secret_value(),),
    )
    spec = _run_spec(application, args.environment)
    first_target = application.inventory.inventory.hosts[0].id
    assert_rm_guard(trace, first_target)
    trace.show_tool_specs(application)
    if trace.debug:
        trace.heading("真实 LLM 交互观测台已启动")
        trace.line(f"model={settings.model}, environment={args.environment}")
        trace.line(
            "警告：终端会打印完整模型上下文和 Tool 输出，可能包含环境敏感信息。"
        )
        trace.line(
            "输入问题开始；命令：/help、/state、/history、/probe-rm、/quit。"
        )
        trace.line("运行中按 Ctrl+C 可取消当前 Run 并退出。")

    state: FleetOpsAgentState | None = None
    try:
        while True:
            user_input = (await asyncio.to_thread(input, "You> ")).strip()
            if not user_input:
                continue
            if user_input in {"/quit", "/exit"}:
                return 0
            if user_input == "/help":
                trace.line(
                    "/state 打印完整 State；/history 只打印 messages；"
                    "/probe-rm 注入并验证 rm -rf 拒绝；/quit 退出。"
                )
                continue
            if user_input == "/state":
                if state is None:
                    trace.line("尚未创建 State，请先输入一个问题。")
                else:
                    trace.show_state(
                        state,
                        label="当前完整 FleetOpsAgentState",
                        force=True,
                    )
                continue
            if user_input == "/history":
                if state is None:
                    trace.line("尚未创建历史，请先输入一个问题。")
                else:
                    trace.heading("当前 State.messages")
                    trace.json_value(
                        [message.model_dump(mode="json") for message in state.messages]
                    )
                continue

            context = _new_context(
                application,
                actor_id=args.actor,
                spec=spec,
                trace=trace,
            )
            if user_input == "/probe-rm":
                if state is None:
                    trace.line("请先完成至少一轮对话，再运行 /probe-rm。")
                    continue
                state = await run_rm_history_probe(
                    application, state, context, trace
                )
                continue

            if state is None:
                outcome = await application.agent.run(
                    FleetOpsRequest(
                        query=user_input,
                        environment_id=args.environment,
                    ),
                    context,
                )
            else:
                outcome = await application.agent.continue_turn(
                    state,
                    user_input,
                    context,
                )
            state = outcome.state
            trace.show_state(state, label="本轮完整 FleetOpsAgentState")
            if trace.debug:
                trace.heading("本轮产品响应")
                if state.response is not None:
                    trace.json_value(state.response.model_dump(mode="json"))
                trace.line(
                    f"run_status={outcome.status.value}, run_id={context.run_id}, "
                    f"llm_calls={outcome.budget.llm_calls}, "
                    f"tool_calls={outcome.budget.tool_calls}"
                )
    except asyncio.CancelledError:
        trace.line("当前 Run 已取消。")
        return 130
    finally:
        await application.close()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fleetops-live-test",
        description=(
            "Run the real FleetOps LLM/Tool loop while printing LLM boundaries, "
            "Runtime events, message history, and the complete Agent State."
        ),
    )
    parser.add_argument("--environment", default="demo")
    parser.add_argument("--actor", default="fleetops-live-test")
    return parser


def _startup_menu(
    *,
    stream: TextIO = sys.stdout,
    input_fn: Callable[[str], str] | None = None,
) -> bool | None:
    """Return the selected debug mode, or None when the user exits."""

    read = input if input_fn is None else input_fn
    debug = False
    while True:
        print("1：开始对话", file=stream)
        print(f"2：调试模式：{str(debug).lower()}", file=stream)
        print("3：退出", file=stream, flush=True)
        try:
            choice = read("请选择> ").strip()
        except EOFError:
            return None
        if choice == "1":
            return debug
        if choice == "2":
            debug = not debug
            continue
        if choice == "3":
            return None


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        debug = _startup_menu()
        if debug is None:
            return 0
        return asyncio.run(_interactive(args, debug=debug))
    except KeyboardInterrupt:
        print("\nFleetOps live test interrupted by user.", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"FleetOps live test failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
