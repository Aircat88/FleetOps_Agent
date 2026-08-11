from __future__ import annotations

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


class ClosureInput:
    def __init__(self) -> None:
        self.operator: OperatorSession | None = None
        self.step = 0

    async def __call__(self, _prompt: str) -> str:
        self.step += 1
        if self.step == 1:
            return (
                "完成一个只读验证任务：先调用 list_files 找到 fixture.txt，再调用 "
                "read_file 读取它，然后必须调用 calculator_calculate_expression 计算 "
                "17*19。最后只用一句话同时给出文件原文和计算结果。"
            )
        await self._wait_for("idle")
        return "/quit"

    async def _wait_for(self, prefix: str) -> None:
        for _ in range(1_800):
            assert self.operator is not None
            if self.operator.toolbar_status().startswith(prefix):
                return
            await asyncio.sleep(0.1)
        raise TimeoutError(f"operator did not reach {prefix}")


async def main() -> None:
    root = Path("tmp/review-closure").resolve()
    transcript_root = root / "data" / "transcripts"
    settings = LLMSettings()
    redactor = SecretRedactor((settings.api_key.get_secret_value(),))
    transcript = SessionTranscript(
        transcript_root,
        environment_id="demo",
        debug=False,
        redactor=redactor,
    )
    scripted = ClosureInput()
    io = ConsoleIO(transcript=transcript, async_input_fn=scripted)
    trace = ConsoleTracePrinter(io, debug=False, transcript=transcript)
    application = build_fleetops_application(
        ObservedLLM(build_llm_client(settings), trace),
        environment_id="demo",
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
        operator = OperatorSession(application, io, environment_id="demo")
        scripted.operator = operator
        result = await operator.run()
        status = result.value
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        await application.close()
        transcript.finish(status, error=error)


if __name__ == "__main__":
    asyncio.run(main())
