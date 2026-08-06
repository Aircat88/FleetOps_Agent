"""The single command-line entry point for the FleetOps product."""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence
from pathlib import Path
import sys
from typing import Callable, TextIO

from fleetops.bootstrap.application import build_fleetops_application
from fleetops.bootstrap.runtime import build_llm_client
from fleetops.agents.fleetops.prompts import PROMPT_VERSION
from fleetops.config.llm import LLMSettings
from fleetops.console.display import (
    ConsoleIO,
    ConsoleProductEventSink,
    ConsoleRuntimeEventSink,
    ConsoleTracePrinter,
    ObservedLLM,
)
from fleetops.console.session import ConsoleExit, OperatorSession
from fleetops.console.transcript import SessionTranscript
from fleetops.security.redaction import SecretRedactor


PROGRAM_NAME = "fleetops-console"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROGRAM_NAME,
        description="Start the FleetOps Operator Console.",
    )
    parser.add_argument("--environment", default="demo")
    parser.add_argument(
        "--transcript-dir",
        type=Path,
        default=Path("conversation_history"),
        help="Directory for one detailed JSONL transcript per Console Session.",
    )
    return parser


def _startup_menu(
    *,
    debug: bool = False,
    stream: TextIO = sys.stdout,
    input_fn: Callable[[str], str] | None = None,
) -> bool | None:
    """Return the selected debug mode, or None when the user exits."""

    read = input if input_fn is None else input_fn
    while True:
        print("\nFleetOps Operator Console", file=stream)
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


async def _interactive(
    args: argparse.Namespace,
    *,
    debug: bool,
    stream: TextIO = sys.stdout,
    input_fn: Callable[[str], str] | None = None,
) -> ConsoleExit:
    settings = LLMSettings()
    redactor = SecretRedactor((settings.api_key.get_secret_value(),))
    transcript = SessionTranscript(
        args.transcript_dir,
        environment_id=args.environment,
        debug=debug,
        redactor=redactor,
    )
    io = ConsoleIO(stream, input_fn=input_fn, transcript=transcript)
    trace = ConsoleTracePrinter(io, debug=debug, transcript=transcript)
    io.line(f"FleetOps> 本次完整会话记录：{transcript.path}")
    application = None
    finish_status = "failed"
    finish_error = None
    try:
        observed_llm = ObservedLLM(build_llm_client(settings), trace)
        application = build_fleetops_application(
            observed_llm,
            environment_id=args.environment,
            redaction_secrets=(settings.api_key.get_secret_value(),),
            product_event_sink=ConsoleProductEventSink(
                io, transcript=transcript
            ),
            runtime_event_sink=ConsoleRuntimeEventSink(
                io,
                debug=debug,
                transcript=transcript,
            ),
            session_run_observer=transcript,
        )
        await application.start()
        io.line(
            "FleetOps> "
            f"environment={args.environment} | "
            f"agent={application.agent.descriptor.version} | "
            f"prompt={PROMPT_VERSION} | "
            f"policy={application.runtime.policy_version}"
        )
        if debug:
            io.line(
                "FleetOps> 调试模式会打印完整模型上下文和 Tool 输出，"
                "请勿在共享终端中暴露敏感信息。"
            )
        trace.show_tool_specs(application)
        result = await OperatorSession(
            application,
            io,
            environment_id=args.environment,
        ).run()
        finish_status = result.value
        return result
    except asyncio.CancelledError:
        finish_status = "cancelled"
        finish_error = "CancelledError"
        raise
    except Exception as exc:
        finish_error = f"{type(exc).__name__}: {exc}"
        transcript.record(
            "console_session_error",
            {"error_type": type(exc).__name__, "message": str(exc)},
        )
        raise
    finally:
        try:
            if application is not None:
                await application.close()
        except Exception as exc:
            finish_status = "failed"
            finish_error = f"{type(exc).__name__}: {exc}"
            transcript.record(
                "application_close_error",
                {"error_type": type(exc).__name__, "message": str(exc)},
            )
            raise
        finally:
            transcript.finish(finish_status, error=finish_error)
            if transcript.write_error is not None:
                print(
                    "FleetOps Operator Console transcript warning: "
                    f"{transcript.write_error}",
                    file=sys.stderr,
                )


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    debug = False
    try:
        while True:
            selected = _startup_menu(debug=debug)
            if selected is None:
                return 0
            debug = selected
            result = asyncio.run(_interactive(args, debug=debug))
            if result is ConsoleExit.PROGRAM:
                return 0
    except KeyboardInterrupt:
        print("\nFleetOps Operator Console interrupted by user.", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"FleetOps Operator Console failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
