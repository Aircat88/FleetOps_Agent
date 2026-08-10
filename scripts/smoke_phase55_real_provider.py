"""Scripted real-provider Console scenarios used by the PowerShell smoke entry."""

from __future__ import annotations

import argparse
import asyncio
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
            if status.startswith("idle") and status.endswith("queued: 0"):
                return "/quit"
            if status.startswith("waiting"):
                raise RuntimeError(f"scripted smoke blocked: {status}")
            await asyncio.sleep(0.1)
        raise TimeoutError("scripted smoke did not return to idle within 120 seconds")


async def run_scenario(
    environment: str,
    transcript_root: Path,
    steps: tuple[str | float, ...],
) -> None:
    settings = LLMSettings()
    redactor = SecretRedactor((settings.api_key.get_secret_value(),))
    transcript = SessionTranscript(
        transcript_root,
        environment_id=environment,
        debug=False,
        redactor=redactor,
    )
    scripted = ScriptedInput(steps)
    io = ConsoleIO(transcript=transcript, async_input_fn=scripted)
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
    try:
        await application.start()
        operator = OperatorSession(application, io, environment_id=environment)
        scripted.operator = operator
        result = await operator.run()
        status = result.value
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        await application.close()
        transcript.finish(status, error=error)


async def async_main(environment: str, transcript_root: Path) -> None:
    await run_scenario(
        environment,
        transcript_root,
        (
            "/mode full-auto",
            "用两段简短文字解释 FleetOps Session 如何恢复。",
            "读取 fixture.txt，在 result.txt 写入其内容和 VERIFIED，并检查 result.txt。",
            "总结前两轮结果。",
            "<wait-idle>",
        ),
    )
    await run_scenario(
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


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--environment", default="demo")
    parser.add_argument("--transcript-dir", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(async_main(args.environment, args.transcript_dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
