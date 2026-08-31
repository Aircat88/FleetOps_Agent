"""The single command-line entry point for the FleetOps product."""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Mapping, Sequence
from pathlib import Path
import sys
import traceback
from typing import Callable, TextIO

from fleetops.bootstrap.application import build_fleetops_application
from fleetops.config.application import FleetOpsSettings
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
from fleetops.llm.client import LLMClient
from fleetops.model_configuration.bootstrap import initialize_model_configuration
from fleetops.model_configuration.service import ModelRuntimeRegistry
from fleetops.security.redaction import SecretRedactor


PROGRAM_NAME = "fleetops-console"


class _ObservedModelRegistry(Mapping[str, LLMClient]):
    """Keep Console diagnostics while reading the live model registry."""

    def __init__(self, registry: ModelRuntimeRegistry, trace: ConsoleTracePrinter) -> None:
        self._registry = registry
        self._trace = trace
        self._revision = -1
        self._clients: dict[str, ObservedLLM] = {}

    def __getitem__(self, profile_id: str) -> LLMClient:
        snapshot = self._registry.snapshot
        if snapshot.revision != self._revision:
            self._revision = snapshot.revision
            self._clients.clear()
        client = self._clients.get(profile_id)
        if client is None:
            client = ObservedLLM(snapshot.clients[profile_id], self._trace)
            self._clients[profile_id] = client
        return client

    def __iter__(self):
        return iter(self._registry)

    def __len__(self) -> int:
        return len(self._registry)

    @property
    def profiles(self):
        return self._registry.profiles

    @property
    def default_profile_id(self) -> str | None:
        return self._registry.default_profile_id

    def is_routable_chat_profile(self, profile_id: str) -> bool:
        return self._registry.is_routable_chat_profile(profile_id)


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
    redactor = SecretRedactor()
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
        application_settings = FleetOpsSettings(_env_file=None)
        model_runtime = await initialize_model_configuration(application_settings)
        registry = model_runtime.registry
        default_profile_id = registry.default_profile_id
        if default_profile_id is None:
            raise RuntimeError(
                "No chat model is configured. Start `fleetops-console webui` "
                "and configure a model in Settings."
            )
        observed_registry = _ObservedModelRegistry(registry, trace)
        observed_llm = observed_registry[default_profile_id]
        application = build_fleetops_application(
            observed_llm,
            model_profiles=registry.profiles,
            model_runtime_registry=observed_registry,
            model_configuration=model_runtime.service,
            application_settings=application_settings,
            environment_id=args.environment,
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
        model_runtime.service.set_publish_listener(
            lambda snapshot: object.__setattr__(
                application, "model_profiles", snapshot.profiles
            )
        )

        def update_redaction(secrets: tuple[str, ...]) -> None:
            redactor.replace_secrets(secrets)
            if application.redactor is not None:
                application.redactor.replace_secrets(secrets)

        model_runtime.service.set_redaction_listener(update_redaction)
        await model_runtime.service.refresh_runtime()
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
