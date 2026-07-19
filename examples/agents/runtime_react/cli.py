"""Interactive command-line demo for RuntimeReActAgent."""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
import sys
from threading import Event, Thread
import time
from typing import Sequence

from examples.agents.runtime_react.agent import (
    AGENT_ID,
    AGENT_VERSION,
    RuntimeReActAgent,
)
from examples.agents.runtime_react.calculator import calculator_registration
from examples.agents.runtime_react.demo_tools import DemoTargetResolver
from examples.agents.runtime_react.prompts import PROMPT_VERSION
from examples.agents.runtime_react.schemas import (
    ChatTurn,
    ReactChatRequest,
    ReactChatResponse,
)
from examples.agents.runtime_react.workflow import WORKFLOW_ID, WORKFLOW_VERSION
from fleetops.agent_runtime.events import RuntimeEventType
from fleetops.agent_runtime.run_context import RunSpec
from fleetops.agent_runtime.workflow.types import RunStatus
from fleetops.bootstrap.runtime import (
    RuntimeBundle,
    build_deepseek_llm,
    build_runtime,
    new_run_context,
)
from fleetops.config.llm import LLMSettings
from fleetops.config.runtime import RuntimeSettings
from fleetops.security.redaction import SecretRedactor
from fleetops.testing.fake_event_sink import MemoryEventSink
from fleetops.testing.fake_ports import (
    MemoryAuditPort,
    MemoryEvidencePort,
    StaticPolicy,
)

EXIT_COMMANDS = {"/exit", "/quit", "/q"}


class Spinner:
    def __init__(self, message: str = "Waiting for RuntimeReActAgent") -> None:
        self._message = message
        self._stop = Event()
        self._thread: Thread | None = None
        self._enabled = sys.stderr.isatty()

    def start(self) -> None:
        if not self._enabled:
            return
        self._stop.clear()
        self._thread = Thread(target=self._spin, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if not self._enabled:
            return
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
        sys.stderr.write("\r" + " " * (len(self._message) + 8) + "\r")
        sys.stderr.flush()

    def _spin(self) -> None:
        frames = "|/-\\"
        index = 0
        while not self._stop.is_set():
            sys.stderr.write(f"\r{self._message} {frames[index % len(frames)]}")
            sys.stderr.flush()
            index += 1
            time.sleep(0.12)


@dataclass(frozen=True, slots=True)
class DemoSession:
    bundle: RuntimeBundle
    agent: RuntimeReActAgent
    environment_id: str
    actor_id: str


def build_demo_session(
    *, environment_id: str, actor_id: str, enable_tools: bool
) -> DemoSession:
    # Required values are loaded from .env/environment by BaseSettings.
    llm_settings = LLMSettings()  # type: ignore[call-arg]
    registrations = (calculator_registration(),) if enable_tools else ()
    if registrations and not llm_settings.tool_calling:
        raise ValueError(
            "The calculator requires FLEETOPS_LLM_TOOL_CALLING=true after a "
            "successful provider capability smoke test. Use --no-tools for "
            "ordinary conversation."
        )
    bundle = build_runtime(
        build_deepseek_llm(llm_settings),
        RuntimeSettings(),
        registrations,
        StaticPolicy(),
        DemoTargetResolver(),
        MemoryAuditPort(),
        MemoryEvidencePort(),
        SecretRedactor((llm_settings.api_key.get_secret_value(),)),
    )
    return DemoSession(
        bundle=bundle,
        agent=RuntimeReActAgent.create(bundle.runtime, bundle.toolset.definitions),
        environment_id=environment_id,
        actor_id=actor_id,
    )


async def run_turn(
    session: DemoSession,
    query: str,
    history: tuple[ChatTurn, ...],
) -> ReactChatResponse:
    bundle = session.bundle
    spec = RunSpec(
        agent_id=AGENT_ID,
        agent_version=AGENT_VERSION,
        workflow_id=WORKFLOW_ID,
        workflow_version=WORKFLOW_VERSION,
        environment_id=session.environment_id,
        model_id=bundle.model_id,
        tool_names=bundle.toolset.names,
        prompt_version=PROMPT_VERSION,
        policy_version=bundle.policy_version,
    )
    event_sink = MemoryEventSink()
    context = new_run_context(
        bundle,
        session.actor_id,
        spec,
        event_sink,
    )
    spinner = Spinner()
    spinner.start()
    try:
        outcome = await session.agent.run(
            ReactChatRequest(
                query=query,
                environment_id=session.environment_id,
                history=history,
            ),
            context,
        )
    finally:
        spinner.stop()
    if outcome.status is not RunStatus.COMPLETED:
        llm_failure = next(
            (
                event
                for event in reversed(event_sink.events)
                if event.type is RuntimeEventType.LLM_FAILED
            ),
            None,
        )
        if llm_failure is not None:
            category = llm_failure.payload.get("category", "unknown")
            status_code = llm_failure.payload.get("status_code")
            status = f", HTTP {status_code}" if status_code is not None else ""
            raise RuntimeError(f"Model call failed: {category}{status}")
        raise RuntimeError(outcome.error_message or "Agent run did not complete")
    if outcome.state.response is None:
        raise RuntimeError("Agent completed without a response")
    return outcome.state.response


def _print_response(response: ReactChatResponse) -> None:
    print(f"\nAssistant: {response.answer}")
    for observation in response.tool_observations:
        print(
            f"  [tool {observation.tool_name}: {observation.status.value}] "
            f"{observation.summary}"
        )


async def run_interactive(args: argparse.Namespace) -> int:
    session = build_demo_session(
        environment_id=args.environment,
        actor_id=args.actor,
        enable_tools=not args.no_tools,
    )
    history: list[ChatTurn] = []
    print("=" * 72)
    print("FleetOps RuntimeReActAgent teaching demo")
    print("=" * 72)
    print("Commands: /clear clears history; /help shows help; /exit exits.")
    if args.no_tools:
        print("Tool calling is disabled; this session behaves as governed chat.")
    else:
        print("Available governed tool: calculator_evaluate")

    while True:
        try:
            query = input("\nYou: ").strip()
        except EOFError:
            print("\nBye.")
            return 0
        if not query:
            continue
        command = query.lower()
        if command in EXIT_COMMANDS:
            print("Bye.")
            return 0
        if command == "/clear":
            history.clear()
            print("Conversation history cleared.")
            continue
        if command == "/help":
            print("Enter a message, or use /clear, /help, /exit, /quit, /q.")
            continue

        try:
            response = await run_turn(session, query, tuple(history))
        except asyncio.CancelledError:
            print("\nAgent run cancelled.", file=sys.stderr)
            return 130
        except Exception as exc:
            print(f"\nAgent run failed: {exc}", file=sys.stderr)
            continue
        _print_response(response)
        history.extend(
            (
                ChatTurn(role="user", content=query),
                ChatTurn(role="assistant", content=response.answer),
            )
        )
        max_items = args.history_turns * 2
        if len(history) > max_items:
            history = history[-max_items:]


async def run_once(args: argparse.Namespace) -> int:
    session = build_demo_session(
        environment_id=args.environment,
        actor_id=args.actor,
        enable_tools=not args.no_tools,
    )
    response = await run_turn(session, args.question, ())
    _print_response(response)
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Chat with the WorkflowRunner-based RuntimeReActAgent example."
    )
    parser.add_argument("-q", "--question", help="ask once and exit")
    parser.add_argument("--environment", default="demo")
    parser.add_argument("--actor", default="react-demo-cli")
    parser.add_argument(
        "--history-turns",
        type=int,
        default=8,
        help="maximum user/assistant turn pairs retained by the CLI",
    )
    parser.add_argument(
        "--no-tools",
        action="store_true",
        help="disable calculator tool calling for ordinary conversation",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    stdout_reconfigure = getattr(sys.stdout, "reconfigure", None)
    stderr_reconfigure = getattr(sys.stderr, "reconfigure", None)
    if callable(stdout_reconfigure):
        stdout_reconfigure(encoding="utf-8")
    if callable(stderr_reconfigure):
        stderr_reconfigure(encoding="utf-8")
    parser = _parser()
    args = parser.parse_args(argv)
    if args.history_turns <= 0:
        parser.error("--history-turns must be positive")
    try:
        return asyncio.run(run_once(args) if args.question else run_interactive(args))
    except KeyboardInterrupt:
        print("\nBye.")
        return 130
    except Exception as exc:
        print(f"RuntimeReActAgent demo failed: {exc}", file=sys.stderr)
        return 1
