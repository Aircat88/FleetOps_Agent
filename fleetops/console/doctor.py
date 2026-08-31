"""Doctor command orchestration and safe rendering."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from typing import TextIO

from fleetops.bootstrap.preflight import PreflightCheck, PreflightReport, run_preflight
from fleetops.config.application import FleetOpsSettings
from fleetops.llm.events import LLMStreamEventType
from fleetops.llm.errors import LLMCallError
from fleetops.llm.retry import LLMRetryPolicy
from fleetops.llm.types import (
    FinishReason,
    LLMMessage,
    LLMRequest,
    LLMRole,
    LLMToolSpec,
)
from fleetops.model_configuration.bootstrap import initialize_model_configuration


async def run_doctor(environment_id: str, *, online: bool) -> PreflightReport:
    report = run_preflight(environment_id)
    if not online or not report.ok:
        return report
    check = await _online_provider_check()
    return replace(report, checks=(*report.checks, check))


async def _online_provider_check() -> PreflightCheck:
    model_runtime = await initialize_model_configuration(
        FleetOpsSettings(_env_file=None)
    )
    profile_id = model_runtime.registry.default_profile_id
    if profile_id is None:
        return PreflightCheck(
            "provider.online",
            "error",
            "no routable chat model is configured",
            "Open WebUI Settings and configure a chat model before running the online check.",
        )
    client = model_runtime.registry[profile_id]
    timeout_seconds = 30.0
    stage = "text"
    try:
        text_deltas = 0
        text_finish_reason = None
        async with asyncio.timeout(timeout_seconds):
            async for event in _stream_probe(client,
                LLMRequest(
                    messages=(
                        LLMMessage(
                            role=LLMRole.USER,
                            content="Reply with the three words: FleetOps stream probe",
                        ),
                    ),
                    max_output_tokens=256,
                ), timeout_seconds,
            ):
                if event.type is LLMStreamEventType.TEXT_DELTA:
                    text_deltas += 1
                elif event.type is LLMStreamEventType.RESPONSE_FINISH:
                    text_finish_reason = event.finish_reason
        if text_deltas < 2 or (
            text_finish_reason is None
            or text_finish_reason is FinishReason.LENGTH
        ):
            raise RuntimeError(
                "expected multiple complete text deltas; "
                f"got deltas={text_deltas}, finish={text_finish_reason}"
            )
        tool_calls = 0
        tool_finish_reason = None
        stage = "tool"
        async with asyncio.timeout(timeout_seconds):
            async for event in _stream_probe(client,
                LLMRequest(
                    messages=(
                        LLMMessage(
                            role=LLMRole.USER,
                            content=(
                                "Use fleetops_doctor_echo now. Set value to exactly "
                                "probe. Do not answer with text."
                            ),
                        ),
                    ),
                    tools=(
                        LLMToolSpec(
                            name="fleetops_doctor_echo",
                            description=(
                                "Echo a diagnostic value. For this probe, call it "
                                "with value equal to probe."
                            ),
                            input_schema={
                                "type": "object",
                                "properties": {
                                    "value": {
                                        "type": "string",
                                        "description": "The literal diagnostic value probe",
                                    }
                                },
                                "required": ["value"],
                                "additionalProperties": False,
                            },
                        ),
                    ),
                    tool_choice="auto",
                    max_output_tokens=256,
                ), timeout_seconds,
            ):
                if event.type is LLMStreamEventType.TOOL_CALL:
                    arguments = json.loads(event.arguments_json or "")
                    if (
                        event.name != "fleetops_doctor_echo"
                        or arguments != {"value": "probe"}
                    ):
                        raise RuntimeError("provider returned an unexpected tool call")
                    tool_calls += 1
                elif event.type is LLMStreamEventType.RESPONSE_FINISH:
                    tool_finish_reason = event.finish_reason
        if tool_calls != 1 or (
            tool_finish_reason is None
            or tool_finish_reason.value != "tool_calls"
        ):
            raise RuntimeError(
                "expected one complete tool call with finish_reason=tool_calls; "
                f"got calls={tool_calls}, finish={tool_finish_reason}"
            )
        return PreflightCheck(
            "provider.online",
            "ok",
            f"model={profile_id}, streaming=true, tool_calling=true",
        )
    except LLMCallError as exc:
        details = [f"category={exc.info.category.value}"]
        if exc.info.status_code is not None:
            details.append(f"status={exc.info.status_code}")
        if exc.info.provider_code is not None:
            details.append(f"code={exc.info.provider_code}")
        return PreflightCheck(
            "provider.online",
            "error",
            f"{stage} probe failed: " + ", ".join(details),
            _provider_fix(exc),
        )
    except Exception as exc:
        return PreflightCheck(
            "provider.online",
            "error",
            f"{stage} probe failed: {type(exc).__name__}: {exc}",
            "Verify base URL, API key, model ID, streaming, and tool-calling support.",
        )


def _provider_fix(exc: LLMCallError) -> str:
    if exc.info.category.value in {"provider_error", "rate_limit", "timeout", "connection"}:
        return (
            "The provider or its upstream model pool is temporarily unavailable; "
            "retry later and check provider status if the failure persists."
        )
    return "Verify base URL, API key, model ID, streaming, and tool-calling support."


async def _stream_probe(client, request: LLMRequest, timeout_seconds: float):
    retry = LLMRetryPolicy()
    attempt = 1
    while True:
        emitted = False
        try:
            async with asyncio.timeout(min(timeout_seconds, 30.0)):
                async for event in client.stream(request):
                    emitted = True
                    yield event
            return
        except LLMCallError as exc:
            delay = None if emitted else retry.delay_for(exc.info, attempt)
            if delay is None:
                raise
            await asyncio.sleep(delay)
            attempt += 1


def render_doctor(report: PreflightReport, stream: TextIO) -> None:
    print(f"FleetOps doctor | environment={report.environment_id}", file=stream)
    for check in report.checks:
        print(f"[{check.status.upper()}] {check.name}: {check.summary}", file=stream)
        if check.fix:
            print(f"  fix: {check.fix}", file=stream)
