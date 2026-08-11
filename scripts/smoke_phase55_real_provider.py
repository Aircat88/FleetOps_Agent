"""Scripted real-provider Console scenarios used by the PowerShell smoke entry."""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
import hashlib
from io import StringIO
import json
from pathlib import Path

from fleetops.bootstrap.application import build_fleetops_application
from fleetops.bootstrap.runtime import build_llm_client
from fleetops.config.llm import LLMSettings
from fleetops.console.display import (
    ConsoleIO,
    ConsoleProductEventSink,
    ConsoleRuntimeEventSink,
    ConsoleTracePrinter,
    ObservedLLM,
)
from fleetops.console.session import OperatorSession
from fleetops.console.transcript import SessionTranscript
from fleetops.security.redaction import SecretRedactor


class ScriptedInput:
    def __init__(self, steps: tuple[str | float, ...]) -> None:
        self._steps = iter(steps)
        self.operator: OperatorSession | None = None

    async def __call__(self, _prompt: str) -> str:
        value = next(self._steps)
        if isinstance(value, float):
            await asyncio.sleep(value)
            return await self(_prompt)
        if value != "<wait-idle>":
            return value
        for _ in range(1_200):
            assert self.operator is not None
            status = self.operator.toolbar_status()
            if (
                not self.operator._active_turn
                and self.operator._turn_queue.size == 0
                and status.startswith("READY")
            ):
                return "/quit"
            if status.startswith("WAITING"):
                raise RuntimeError(f"scripted smoke blocked: {status}")
            await asyncio.sleep(0.1)
        raise TimeoutError("scripted smoke did not return to idle within 120 seconds")


@dataclass(frozen=True, slots=True)
class ScenarioResult:
    transcript_path: Path
    state: dict[str, object]


async def run_scenario(
    environment: str,
    transcript_root: Path,
    steps: tuple[str | float, ...],
) -> ScenarioResult:
    settings = LLMSettings()
    redactor = SecretRedactor((settings.api_key.get_secret_value(),))
    transcript = SessionTranscript(
        transcript_root,
        environment_id=environment,
        debug=False,
        redactor=redactor,
    )
    scripted = ScriptedInput(steps)
    io = ConsoleIO(
        StringIO(), transcript=transcript, async_input_fn=scripted,
        redactor=redactor,
    )
    trace = ConsoleTracePrinter(io, debug=False, transcript=transcript)
    application = build_fleetops_application(
        ObservedLLM(build_llm_client(settings), trace),
        environment_id=environment,
        redaction_secrets=(settings.api_key.get_secret_value(),),
        product_event_sink=ConsoleProductEventSink(io, transcript=transcript),
        runtime_event_sink=ConsoleRuntimeEventSink(
            io, debug=False, transcript=transcript
        ),
        session_run_observer=transcript,
    )
    status = "failed"
    error = None
    scenario: ScenarioResult | None = None
    try:
        await application.start()
        previous_sessions = {
            item.session_id
            for item in await application.session_store.list_sessions(
                actor_id="fleetops-console"
            )
        }
        operator = OperatorSession(
            application, io, environment_id=environment,
            model_id=application.agent.runtime.llm.model_id,
        )
        scripted.operator = operator
        result = await operator.run()
        status = result.value
        sessions = tuple(
            item
            for item in await application.session_store.list_sessions(
                actor_id="fleetops-console"
            )
            if item.session_id not in previous_sessions
        )
        if len(sessions) != 1:
            raise AssertionError(
                f"scenario created {len(sessions)} Sessions instead of one"
            )
        session = sessions[0]
        runs = await application.session_store.list_runs(session.session_id)
        messages = await application.session_store.list_messages(session.session_id)
        calls = await application.session_store.list_tool_calls(session.session_id)
        plan = await application.session_store.get_task_plan(session.session_id)
        scenario = ScenarioResult(
            transcript_path=transcript.path,
            state={
                "session": {
                    "session_id": session.session_id,
                    "status": session.status.value,
                    "phase": session.phase.value,
                    "mode": session.mode.value,
                    "revision": session.revision,
                    "workspace_root": session.workspace_root,
                },
                "runs": [
                    {
                        "run_id": item.run_id,
                        "status": item.status.value,
                        "cancel_reason": item.cancel_reason,
                        "llm_calls": item.llm_calls,
                        "tool_calls": item.tool_calls,
                    }
                    for item in runs
                ],
                "messages": [
                    {
                        "sequence": item.sequence,
                        "run_id": item.run_id,
                        "role": item.role.value,
                        "content": item.content,
                        "protocol": dict(item.protocol),
                    }
                    for item in messages
                ],
                "tool_calls": [
                    {
                        "call_id": item.source_call_id,
                        "run_id": item.source_run_id,
                        "tool_name": item.tool_name,
                        "status": item.status.value,
                        "task_plan_id": item.task_plan_id,
                        "task_plan_revision": item.task_plan_revision,
                        "error": dict(item.error) if item.error else None,
                    }
                    for item in calls
                ],
                "task_plan": plan.model_dump(mode="json") if plan else None,
            },
        )
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        await application.close()
        transcript.finish(status, error=error)
    assert scenario is not None
    return scenario


async def run_task_plan_resume_probe(
    environment: str, workspace: Path
) -> dict[str, object]:
    settings = LLMSettings()
    application = build_fleetops_application(
        build_llm_client(settings),
        environment_id=environment,
        redaction_secrets=(settings.api_key.get_secret_value(),),
    )
    await application.start()
    try:
        proposed = await application.sessions.start_session(
            query=(
                "在工作区创建 approval_resume.txt，文件内容必须严格为 "
                "APPROVAL_RESUME_OK 加一个换行。"
            ),
            environment_id=environment,
            actor_id="fleetops-console",
        )
        if proposed.response.status.value != "needs_plan_approval":
            raise AssertionError(
                "default-mode probe did not request TaskPlan approval: "
                f"{proposed.response.status.value}"
            )
        plan = proposed.response.task_plan
        assert plan is not None
        before = await application.session_store.list_tool_calls(
            proposed.session_id
        )
        frozen = tuple(
            item for item in before if item.tool_name == "create_file"
        )
        if len(frozen) != 1 or frozen[0].status.value != "pending":
            raise AssertionError(f"unexpected frozen create_file calls: {frozen}")

        completed = await application.sessions.approve_task_plan(
            session_id=proposed.session_id,
            plan_revision=plan.revision,
            actor_id="fleetops-console",
            expected_revision=proposed.revision,
        )
        if completed.response.status.value != "answered":
            raise AssertionError(
                "approved TaskPlan did not complete directly: "
                f"{completed.response.status.value}"
            )
        approval_run = await application.session_store.get_run(completed.run_id)
        assert approval_run is not None
        if approval_run.llm_calls != 1:
            raise AssertionError(
                "approval Run must execute first and call the model only for the "
                f"final answer; observed {approval_run.llm_calls} LLM calls"
            )
        after = await application.session_store.list_tool_calls(
            proposed.session_id
        )
        creates = tuple(
            item for item in after if item.tool_name == "create_file"
        )
        if len(creates) != 1 or creates[0].status.value != "completed":
            raise AssertionError(f"create_file was regenerated or not completed: {creates}")
        call = creates[0]
        if (
            call.source_call_id != frozen[0].source_call_id
            or call.source_run_id != proposed.run_id
            or call.operation_run_id != completed.run_id
            or call.task_plan_id != plan.plan_id
        ):
            raise AssertionError("approved execution did not resume the frozen ToolCall")
        target = workspace / "approval_resume.txt"
        if target.read_text(encoding="utf-8").replace("\r\n", "\n") != (
            "APPROVAL_RESUME_OK\n"
        ):
            raise AssertionError("approval_resume.txt content mismatch")
        print(
            "SMOKE_PLAN_RESUME "
            f"call_id={call.source_call_id} source_run={call.source_run_id} "
            f"operation_run={call.operation_run_id} llm_calls={approval_run.llm_calls}"
        )
        return {
            "session_id": proposed.session_id,
            "plan_id": plan.plan_id,
            "call_id": call.source_call_id,
            "source_run_id": call.source_run_id,
            "operation_run_id": call.operation_run_id,
            "approval_run_llm_calls": approval_run.llm_calls,
        }
    finally:
        await application.close()


def _events(path: Path) -> list[dict[str, object]]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _turn_results(events: list[dict[str, object]]) -> list[dict[str, object]]:
    return [
        event["data"]
        for event in events
        if event.get("event") == "session_turn_result"
    ]


def _assert_primary(result: ScenarioResult, workspace: Path) -> None:
    events = _events(result.transcript_path)
    turns = _turn_results(events)
    assert turns, "primary scenario produced no Session turn results"
    statuses = [turn["response"]["status"] for turn in turns]
    assert "unable_to_complete" not in statuses, statuses

    expected = "FleetOps phase 5.5 smoke\nVERIFIED\n"
    actual = (workspace / "result.txt").read_text(encoding="utf-8")
    assert actual.replace("\r\n", "\n") == expected, repr(actual)

    calls = result.state["tool_calls"]
    completed = [
        call["tool_name"] for call in calls if call["status"] == "completed"
    ]
    for required in ("read_file", "fleetops_present_plan", "create_file"):
        assert required in completed, (required, completed)
    assert completed.count("read_file") >= 2, completed
    assert completed.index("read_file") < completed.index("create_file"), completed
    assert completed.index("create_file") < len(completed) - 1, completed
    assert "read_file" in completed[completed.index("create_file") + 1 :], completed

    plan = result.state["task_plan"]
    assert plan is not None, "full-auto task did not persist a TaskPlan"
    assert plan["status"] == "approved", plan
    assert plan["workspace_root"] == str(workspace.resolve()), plan

    responses = [
        event["data"]["response"]
        for event in events if event.get("event") == "llm_response"
    ]
    request_id = next(
        (str(item.get("response_id")) for item in responses if item.get("response_id")),
        None,
    )
    assert request_id, "provider returned no response correlation id"
    delta_count = sum(
        1 for event in events
        if event.get("event") == "product_event"
        and event["data"]["event"].get("type") == "text_delta"
    )
    assert delta_count >= 2, delta_count
    create_call = next(
        call for call in calls
        if call["tool_name"] == "create_file" and call["status"] == "completed"
    )
    run = next(
        item for item in result.state["runs"]
        if item["run_id"] == create_call["run_id"]
    )
    assert run["status"] == "completed", run
    content_hash = hashlib.sha256((workspace / "result.txt").read_bytes()).hexdigest()
    session = result.state["session"]
    print(f"SMOKE_PROVIDER_REQUEST request_id={request_id}")
    print(f"SMOKE_STREAM delta_count={delta_count}")
    print(
        "SMOKE_TOOL_CALL "
        f"call_id={create_call['call_id']} name={create_call['tool_name']}"
    )
    print(
        "SMOKE_TOOL_TERMINAL "
        f"call_id={create_call['call_id']} status={create_call['status']}"
    )
    print(
        f"SMOKE_RUN_TERMINAL run_id={run['run_id']} status={run['status']}"
    )
    print(
        f"SMOKE_SESSION session_id={session['session_id']} "
        f"revision={session['revision']}"
    )
    print(
        f"SMOKE_VERIFICATION path={workspace / 'result.txt'} "
        f"content_sha256={content_hash}"
    )


def _assert_cancellation(result: ScenarioResult) -> None:
    events = _events(result.transcript_path)
    runtime_types = [
        event["data"]["event"].get("type")
        for event in events
        if event.get("event") == "runtime_event"
    ]
    assert "run_cancelled" in runtime_types, runtime_types
    turns = _turn_results(events)
    assert turns, "cancellation scenario produced no follow-up result"
    assert turns[-1]["response"]["status"] == "answered", turns[-1]
    assert turns[-1]["response"]["answer"] == "SESSION_CONTINUES", turns[-1]

    runs = result.state["runs"]
    assert any(
        run["status"] == "cancelled"
        and run["cancel_reason"] == "user_requested"
        for run in runs
    ), runs
    assert runs[-1]["status"] == "completed", runs
    messages = result.state["messages"]
    cancelled = [
        message
        for message in messages
        if message["protocol"].get("error", {}).get("code") == "run_cancelled"
    ]
    assert len(cancelled) == 1, messages


async def async_main(
    environment: str,
    transcript_root: Path,
    workspace: Path,
    state_output: Path,
) -> None:
    primary = await run_scenario(
        environment,
        transcript_root,
        (
            "/mode full-auto",
            "用两段简短文字解释 FleetOps Session 如何恢复。",
            (
                "读取 fixture.txt；然后创建 result.txt，写入原文和 VERIFIED；"
                "最后再次读取 result.txt 核验。"
            ),
            "总结前两轮结果。",
            "<wait-idle>",
        ),
    )
    cancellation = await run_scenario(
        environment,
        transcript_root,
        (
            "请逐项输出 100 个编号，每项单独一行。",
            0.5,
            "/cancel",
            "取消后只回答：SESSION_CONTINUES",
            "<wait-idle>",
        ),
    )
    task_plan_resume = await run_task_plan_resume_probe(environment, workspace)
    _assert_primary(primary, workspace)
    _assert_cancellation(cancellation)
    state = {
        "primary": primary.state,
        "cancellation": cancellation.state,
        "task_plan_resume": task_plan_resume,
        "transcripts": [
            str(primary.transcript_path),
            str(cancellation.transcript_path),
        ],
    }
    state_output.write_text(
        json.dumps(state, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print("SMOKE_RESULT PASS")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--environment", default="demo")
    parser.add_argument("--transcript-dir", type=Path, required=True)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--state-output", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(
        async_main(
            args.environment,
            args.transcript_dir,
            args.workspace,
            args.state_output,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
