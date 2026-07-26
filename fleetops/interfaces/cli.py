"""CLI boundary for the single FleetOps product Agent."""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence
import json
import sys

from fleetops.agent_runtime.run_context import RunSpec
from fleetops.agents.fleetops.agent import AGENT_ID, AGENT_VERSION
from fleetops.agents.fleetops.prompts import PROMPT_VERSION
from fleetops.agents.fleetops.schemas import (
    FleetOpsRequest,
    FleetOpsResponse,
    FleetOpsResponseStatus,
)
from fleetops.agents.fleetops.session_schemas import (
    SessionServiceError,
    SessionTurnResult,
)
from fleetops.agents.fleetops.workflow import WORKFLOW_ID, WORKFLOW_VERSION
from fleetops.bootstrap.application import (
    FleetOpsApplication,
    build_fleetops_application,
    new_fleetops_context,
)
from fleetops.bootstrap.runtime import build_llm_client
from fleetops.config.llm import LLMSettings
from fleetops.interfaces.events import (
    ProductEvent,
    ProgressUpdated,
    RetryWaitStarted,
    UserInputRequested,
)
from fleetops.llm.types import LLMMessage, LLMRequest, LLMRole


class ConsoleProductEventSink:
    async def emit(self, event: ProductEvent) -> None:
        if isinstance(event, ProgressUpdated):
            suffix = f"：{event.capability_name}" if event.capability_name else ""
            print(f"FleetOps> {event.message}{suffix}…")
        elif isinstance(event, RetryWaitStarted):
            print(
                f"FleetOps> 模型暂时不可用，{event.delay_seconds:g} 秒后重试"
                f"（第 {event.retry_number} 次）…"
            )
        elif isinstance(event, UserInputRequested):
            print("FleetOps> 需要用户补充信息。")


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


async def _build_application(*, show_progress: bool = False) -> FleetOpsApplication:
    settings = LLMSettings()
    llm = build_llm_client(settings)
    return build_fleetops_application(
        llm,
        redaction_secrets=(settings.api_key.get_secret_value(),),
        product_event_sink=ConsoleProductEventSink() if show_progress else None,
    )


async def run_request(
    query: str,
    environment_id: str,
    *,
    actor_id: str = "fleetops-cli",
) -> FleetOpsResponse:
    application = await _build_application()
    context = new_fleetops_context(
        application,
        actor_id=actor_id,
        spec=_run_spec(application, environment_id),
    )
    try:
        outcome = await application.agent.run(
            FleetOpsRequest(query=query, environment_id=environment_id), context
        )
    finally:
        await application.close()
    if outcome.state.response is None:
        raise RuntimeError(outcome.error_message or "FleetOps produced no response")
    return outcome.state.response


async def run_session_request(
    query: str,
    environment_id: str,
    *,
    actor_id: str = "fleetops-cli",
) -> SessionTurnResult:
    """Formal ask boundary; the returned Session lives only in this application."""
    application = await _build_application()
    try:
        return await application.sessions.start_session(
            query=query,
            environment_id=environment_id,
            actor_id=actor_id,
        )
    finally:
        await application.close()


async def run_chat(
    environment_id: str,
    *,
    actor_id: str = "fleetops-chat",
) -> None:
    application = await _build_application(show_progress=True)
    session_id: str | None = None
    revision: int | None = None
    pending_approval = None
    try:
        while True:
            user_input = (await asyncio.to_thread(input, "You> ")).strip()
            if user_input.lower() in {"exit", "quit"}:
                return
            if not user_input:
                continue
            if pending_approval is not None:
                assert session_id is not None and revision is not None
                plan = pending_approval.plan
                if user_input == "/approve":
                    result = await application.sessions.approve_action(
                        session_id=session_id,
                        plan_id=plan.plan_id,
                        action_plan_hash=plan.action_plan_hash,
                        actor_id=actor_id,
                        expected_revision=revision,
                    )
                    pending_approval = None
                elif user_input == "/deny":
                    metadata = await application.sessions.deny_action(
                        session_id=session_id,
                        plan_id=plan.plan_id,
                        action_plan_hash=plan.action_plan_hash,
                        actor_id=actor_id,
                        expected_revision=revision,
                    )
                    revision = metadata.revision
                    pending_approval = None
                    print("FleetOps> Action plan was denied.")
                    continue
                else:
                    print("FleetOps> This turn requires typed /approve or /deny.")
                    continue
            elif session_id is None:
                result = await application.sessions.start_session(
                    query=user_input,
                    environment_id=environment_id,
                    actor_id=actor_id,
                )
            else:
                assert revision is not None
                result = await application.sessions.submit_message(
                    session_id=session_id,
                    user_input=user_input,
                    actor_id=actor_id,
                    expected_revision=revision,
                )
            session_id = result.session_id
            revision = result.revision
            response = result.response
            if response.status is FleetOpsResponseStatus.NEEDS_USER_INPUT:
                assert response.user_input_request is not None
                print(f"FleetOps> {response.user_input_request.question}")
            elif response.status is FleetOpsResponseStatus.NEEDS_APPROVAL:
                assert response.approval_request is not None
                pending_approval = response.approval_request
                plan = pending_approval.plan
                print("FleetOps> Exact action plan requires approval:")
                print(json.dumps(plan.validated_arguments, ensure_ascii=False, indent=2))
                print(f"plan_id={plan.plan_id}")
                print(f"hash={plan.action_plan_hash}")
                print(f"expires_at={plan.expires_at.isoformat()}")
                print("Type /approve or /deny.")
            else:
                print(f"FleetOps> {response.answer}")
    finally:
        if session_id is not None:
            try:
                metadata = await application.sessions.get_session(
                    session_id=session_id,
                    actor_id=actor_id,
                )
                await application.sessions.close_session(
                    session_id=session_id,
                    actor_id=actor_id,
                    expected_revision=metadata.revision,
                )
            except SessionServiceError:
                pass
        await application.close()


async def _run_live_smoke(prompt: str) -> str:
    settings = LLMSettings()
    llm = build_llm_client(settings)
    response = await llm.generate(
        LLMRequest(
            messages=(LLMMessage(role=LLMRole.USER, content=prompt),),
            temperature=0.0,
            max_output_tokens=128,
        )
    )
    return response.text or ""


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fleetops")
    subparsers = parser.add_subparsers(dest="command", required=True)
    ask = subparsers.add_parser("ask", help="run one FleetOps Agent turn")
    ask.add_argument("query")
    ask.add_argument("--environment", default="demo")
    chat = subparsers.add_parser("chat", help="start an interactive FleetOps session")
    chat.add_argument("--environment", default="demo")
    smoke = subparsers.add_parser(
        "llm-smoke", help="explicitly call the configured LLM endpoint"
    )
    smoke.add_argument("--prompt", default="Reply with: FleetOps LLM smoke OK")
    return parser


async def _async_main(args: argparse.Namespace) -> int:
    try:
        if args.command == "ask":
            result = await run_session_request(args.query, args.environment)
            print(result.model_dump_json(indent=2))
            print(
                "Note: this Session is in-memory only and is lost when the command exits.",
                file=sys.stderr,
            )
            return 0
        if args.command == "chat":
            await run_chat(args.environment)
            return 0
        if args.command == "llm-smoke":
            print(await _run_live_smoke(args.prompt))
            return 0
    except asyncio.CancelledError:
        print("FleetOps run cancelled", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"FleetOps command failed: {exc}", file=sys.stderr)
        return 1
    return 2


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    return asyncio.run(_async_main(args))


if __name__ == "__main__":
    raise SystemExit(main())
