"""The single command-line entry point for the FleetOps product."""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence
from pathlib import Path
import sys
import traceback
from typing import Callable, TextIO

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
from fleetops.console.session import ConsoleExit, OperatorSession
from fleetops.console.doctor import render_doctor, run_doctor
from fleetops.bootstrap.preflight import run_preflight
from fleetops.console.transcript import SessionTranscript
from fleetops.console.renderers import render_exit
from fleetops.security.redaction import SecretRedactor


PROGRAM_NAME = "fleetops-console"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROGRAM_NAME,
        description="Start the FleetOps Operator Console.",
    )
    parser.add_argument("--environment", default="demo")
    parser.add_argument("--debug", action="store_true")
    parser.add_argument(
        "--resume",
        metavar="SESSION_ID",
        help="Resume a persistent Session and replay its visible history.",
    )
    parser.add_argument(
        "--transcript-dir",
        type=Path,
        default=Path("conversation_history"),
        help="Directory for one detailed JSONL transcript per Console Session.",
    )
    commands = parser.add_subparsers(dest="command")
    doctor = commands.add_parser("doctor", help="Validate configuration and capabilities.")
    doctor.add_argument("--online", action="store_true")
    doctor.add_argument("--environment", dest="doctor_environment")
    webui = commands.add_parser("webui", help="Start the local FleetOps browser UI.")
    webui.add_argument("--port", type=int, default=8765)
    webui.add_argument("--environment", dest="webui_environment")
    return parser


async def _interactive(
    args: argparse.Namespace,
    *,
    debug: bool,
    stream: TextIO = sys.stdout,
    input_fn: Callable[[str], str] | None = None,
) -> ConsoleExit:
    settings = LLMSettings()
    redactor = SecretRedactor((settings.api_key.get_secret_value(),))
    terminal = None
    if input_fn is None:
        from fleetops.console.terminal import AsyncConsoleTerminal

        terminal = AsyncConsoleTerminal(redactor=redactor)
    transcript = SessionTranscript(
        args.transcript_dir,
        environment_id=args.environment,
        debug=debug,
        redactor=redactor,
    )
    io = ConsoleIO(
        stream,
        input_fn=input_fn,
        transcript=transcript,
        async_input_fn=terminal.prompt if terminal is not None else None,
        cancel_handler_setter=(
            terminal.set_cancel_handler if terminal is not None else None
        ),
        state_renderer=terminal.render if terminal is not None else None,
        redactor=redactor,
    )
    trace = ConsoleTracePrinter(io, debug=debug, transcript=transcript)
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
        trace.show_tool_specs(application)
        operator = OperatorSession(
            application,
            io,
            environment_id=args.environment,
            model_id=observed_llm.model_id,
            debug=debug,
            resume_session_id=args.resume,
            terminal_size=terminal.get_size() if terminal is not None else (100, 24),
        )
        result = await operator.run()
        finish_status = result.value
        exit_text = render_exit(
            session_id=io.state.session.session_id,
            status=io.state.session.phase,
            environment=args.environment,
            transcript_path=str(transcript.path),
        )
        if terminal is not None:
            await terminal.close()
            print(exit_text, file=stream, flush=True)
        else:
            io.line(exit_text)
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
            if terminal is not None:
                await terminal.close()
            transcript.finish(finish_status, error=finish_error)
            if transcript.write_error is not None:
                print(
                    "FleetOps Operator Console transcript warning: "
                    f"{transcript.write_error}",
                    file=sys.stderr,
                )


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "doctor":
            environment = args.doctor_environment or args.environment
            report = asyncio.run(run_doctor(environment, online=args.online))
            render_doctor(report, sys.stdout)
            return 0 if report.ok else 2
        if args.command == "webui":
            environment = args.webui_environment or args.environment
            report = run_preflight(environment)
            if not report.ok:
                render_doctor(report, sys.stderr)
                return 2
            if not 1 <= args.port <= 65535:
                print("FleetOps WebUI port must be between 1 and 65535.", file=sys.stderr)
                return 2
            from fleetops.webui.server import run_webui

            print(f"FleetOps WebUI listening on http://127.0.0.1:{args.port}")
            run_webui(environment_id=environment, port=args.port)
            return 0
        report = run_preflight(args.environment)
        if not report.ok:
            render_doctor(report, sys.stderr)
            return 2
        if not sys.stdin.isatty():
            print(
                "FleetOps Operator Console requires an interactive terminal. "
                "Use scripts/smoke_phase55_real_provider.ps1 for scripted smoke.",
                file=sys.stderr,
            )
            return 2
        asyncio.run(_interactive(args, debug=args.debug))
        return 0
    except KeyboardInterrupt:
        print("\nFleetOps Operator Console interrupted by user.", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"FleetOps Operator Console failed: {exc}", file=sys.stderr)
        if getattr(args, "debug", False):
            traceback.print_exc()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
