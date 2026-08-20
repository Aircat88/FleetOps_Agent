"""Terminal rendering and observability for the FleetOps Operator Console."""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Awaitable
from dataclasses import fields
from typing import Callable, TextIO

from fleetops.agent_runtime.events import RuntimeEvent
from fleetops.bootstrap.application import FleetOpsApplication
from fleetops.interfaces.events import (
    ActionProgress,
    CapabilityCompleted,
    ContextUsageUpdated,
    ProductEvent,
    ProgressUpdated,
    RetryWaitStarted,
    TurnCompleted,
    TextDelta,
    ToolInputStatus,
    UserInputRequested,
)
from fleetops.llm.client import LLMClient
from fleetops.llm.collector import LLMStreamCollector, collect_stream
from fleetops.llm.events import LLMStreamEvent
from fleetops.llm.types import LLMRequest, LLMResponse, ModelCapabilities
from fleetops.console.transcript import SessionTranscript
from fleetops.security.redaction import SecretRedactor
from fleetops.console.renderers import render_entry, render_interaction
from fleetops.console.view_model import (
    AssistantCompleted,
    AssistantDelta,
    AssistantStarted,
    CommandSucceeded,
    ConsoleUiReducer,
    ConsoleViewState,
    ToolCompleted,
    ToolCancelled,
    ToolFailed,
    ToolPrepared,
    ToolStarted,
    ContextTelemetryUpdated,
    TurnCompleted as UiTurnCompleted,
    UiAction,
)


def _ui_action_payload(action: UiAction) -> dict[str, object]:
    """Serialize any UiAction dataclass generically for the transcript.

    Every UiAction is a frozen dataclass. Field-driven serialization keeps the
    console_ui_action transcript event complete without per-action branches:
    adding a new action or a new field (for example a future decision status)
    is recorded automatically. The SessionTranscript redacts strings and falls
    back to str() for non-scalar values before writing JSONL.
    """
    payload = {
        field.name: getattr(action, field.name)
        for field in fields(action)
    }
    payload["action"] = type(action).__name__
    return payload


class ConsoleIO:
    def __init__(
        self,
        stream: TextIO = sys.stdout,
        *,
        input_fn: Callable[[str], str] | None = None,
        transcript: SessionTranscript | None = None,
        async_input_fn: Callable[[str], Awaitable[str]] | None = None,
        cancel_handler_setter: Callable[
            [Callable[[], Awaitable[None]]], None
        ]
        | None = None,
        reducer: ConsoleUiReducer | None = None,
        state_renderer: Callable[[ConsoleViewState], None] | None = None,
        redactor: SecretRedactor | None = None,
    ) -> None:
        self.stream = stream
        self._input = input if input_fn is None else input_fn
        self._transcript = transcript
        self._async_input = async_input_fn
        self._cancel_handler_setter = cancel_handler_setter
        self._latest_llm_text: dict[str, str] = {}
        self.reducer = reducer or ConsoleUiReducer()
        self._state_renderer = state_renderer
        self._redactor = redactor or SecretRedactor()
        self._rendered_entry_count = 0
        self._rendered_active_key: str | None = None
        self._rendered_active_length = 0

    @property
    def transcript_path(self) -> str | None:
        return str(self._transcript.path) if self._transcript is not None else None

    async def read(self, prompt: str) -> str:
        value = (
            await self._async_input(prompt)
            if self._async_input is not None
            else await asyncio.to_thread(self._input, prompt)
        )
        self.event("console_input", {"prompt": prompt, "value": value})
        return value

    def set_cancel_handler(
        self, handler: Callable[[], Awaitable[None]]
    ) -> None:
        if self._cancel_handler_setter is not None:
            self._cancel_handler_setter(handler)

    @property
    def state(self) -> ConsoleViewState:
        return self.reducer.state

    def dispatch(self, action: UiAction) -> ConsoleViewState:
        previous = self.reducer.state
        state = self.reducer.reduce(action)
        self.event("console_ui_action", _ui_action_payload(action))
        if self._state_renderer is not None:
            self._state_renderer(state)
        else:
            self._render_plain_delta(previous, state)
        return state

    def _render_plain_delta(
        self, previous: ConsoleViewState, state: ConsoleViewState
    ) -> None:
        if len(state.scrollback) < self._rendered_entry_count:
            self._rendered_entry_count = 0
            self._rendered_active_key = None
            self._rendered_active_length = 0
        for entry in state.scrollback[self._rendered_entry_count :]:
            if (
                entry.kind.value == "assistant"
                and self._rendered_active_key == f"assistant:{entry.run_id}"
            ):
                self.line()
            else:
                self.line(render_entry(entry))
        self._rendered_entry_count = len(state.scrollback)
        active = state.active
        if active is not None and active.kind == "assistant":
            key = f"assistant:{active.run_id}"
            if self._rendered_active_key != key:
                self.write("\nFLEET\n  ")
                self._rendered_active_key = key
                self._rendered_active_length = 0
            delta = active.content[self._rendered_active_length :]
            if delta:
                self.write(delta)
                self._rendered_active_length = len(active.content)
        elif active is not None and active != previous.active:
            self.line(f"TOOL  {active.activity or active.tool_name or 'running'}")
        if state.decision is not None and state.decision != previous.decision:
            from fleetops.console.renderers import render_state_plain

            decision_only = state.__class__(
                phase=state.phase,
                session=state.session,
                decision=state.decision,
                footer=state.footer,
            )
            self.line(render_state_plain(decision_only))
        if state.notice is not None and state.notice != previous.notice:
            self.line(state.notice.message)

    def start_llm_text(self, run_id: str) -> None:
        self._latest_llm_text[run_id] = ""

    def append_llm_text(self, run_id: str, value: str) -> bool:
        first = not self._latest_llm_text.get(run_id)
        self._latest_llm_text[run_id] = self._latest_llm_text.get(run_id, "") + value
        return first

    def streamed_text(self, run_id: str) -> str:
        return self._latest_llm_text.get(run_id, "")

    def line(self, value: str = "") -> None:
        print(self._display_text(value), file=self.stream, flush=True)
        self.event("console_output", {"value": value})

    def write(self, value: str) -> None:
        print(self._display_text(value), file=self.stream, end="", flush=True)
        self.event("console_output_delta", {"value": value})

    def _display_text(self, value: str) -> str:
        value = self._redactor.redact(value)
        encoding = getattr(self.stream, "encoding", None)
        if not encoding:
            return value
        try:
            value.encode(encoding)
        except UnicodeEncodeError:
            return value.encode(encoding, errors="replace").decode(encoding)
        return value

    def event(self, event: str, data: dict[str, object]) -> None:
        if self._transcript is not None:
            self._transcript.record(event, data)

    def heading(self, title: str) -> None:
        self.line(f"\n{'=' * 18} {title} {'=' * 18}")

    def json_value(self, value: object) -> None:
        self.line(json.dumps(value, ensure_ascii=False, indent=2, default=str))


class ConsoleTracePrinter:
    """Persist every model boundary and optionally render it in debug mode."""

    def __init__(
        self,
        io: ConsoleIO,
        *,
        debug: bool,
        transcript: SessionTranscript | None = None,
    ) -> None:
        self._io = io
        self._transcript = transcript
        self.debug = debug
        self._llm_call = 0
        self._system_printed = False

    def show_tool_specs(self, application: FleetOpsApplication) -> None:
        specs = application.runtime.registry.get_llm_specs(
            application.runtime.toolset.names
        )
        values = [spec.model_dump(mode="json") for spec in specs]
        if self._transcript is not None:
            self._transcript.record("llm_tool_specs", {"tools": values})

    def observe_request(self, request: LLMRequest) -> None:
        self._llm_call += 1
        value = request.model_dump(mode="json")
        if self._transcript is not None:
            self._transcript.record(
                "llm_request",
                {"llm_call": self._llm_call, "request": value},
            )
        if not self.debug:
            return
        self._io.dispatch(CommandSucceeded(
            f"DEBUG LLM REQUEST #{self._llm_call}: "
            f"messages={len(request.messages)}, tools={len(request.tools)}, "
            f"tool_choice={request.tool_choice}",
            f"debug-llm-request:{self._llm_call}",
        ))

    def observe_response(self, response: LLMResponse) -> None:
        value = response.model_dump(mode="json")
        if self._transcript is not None:
            self._transcript.record(
                "llm_response",
                {"llm_call": self._llm_call, "response": value},
            )
        if self.debug:
            usage = response.usage
            self._io.dispatch(CommandSucceeded(
                f"DEBUG LLM RESPONSE #{self._llm_call}: model={response.model}, "
                f"finish={response.finish_reason.value}, latency_ms={response.latency_ms}, "
                f"usage={usage.input_tokens}/{usage.output_tokens}",
                f"debug-llm-response:{self._llm_call}",
            ))

    def observe_error(self, exc: BaseException) -> None:
        if self._transcript is not None:
            self._transcript.record(
                "llm_error",
                {
                    "llm_call": self._llm_call,
                    "error_type": type(exc).__name__,
                    "message": str(exc),
                },
            )


class ObservedLLM:
    def __init__(self, inner: LLMClient, trace: ConsoleTracePrinter) -> None:
        self._inner = inner
        self._trace = trace

    @property
    def model_id(self) -> str:
        return self._inner.model_id

    @property
    def capabilities(self) -> ModelCapabilities:
        return self._inner.capabilities

    async def stream(self, request: LLMRequest):
        self._trace.observe_request(request)
        collector = LLMStreamCollector()
        try:
            async for event in self._inner.stream(request):
                collector.accept(event)
                yield event
        except asyncio.CancelledError as exc:
            self._trace.observe_error(exc)
            raise
        except Exception as exc:
            self._trace.observe_error(exc)
            raise
        self._trace.observe_response(collector.finish())

    async def generate(self, request: LLMRequest) -> LLMResponse:
        return await collect_stream(self.stream(request))


class ConsoleRuntimeEventSink:
    def __init__(
        self,
        io: ConsoleIO,
        *,
        debug: bool,
        transcript: SessionTranscript | None = None,
    ) -> None:
        self._io = io
        self._debug = debug
        self._transcript = transcript

    async def emit(self, event: RuntimeEvent) -> None:
        value = event.to_dict()
        if self._transcript is not None:
            self._transcript.record("runtime_event", {"event": value})
        if self._debug:
            self._io.dispatch(CommandSucceeded(
                f"DEBUG RUNTIME EVENT #{event.sequence}: {event.type.value} "
                f"run={event.run_id}",
                f"debug-runtime:{event.run_id}:{event.sequence}",
            ))


class ConsoleProductEventSink:
    def __init__(
        self,
        io: ConsoleIO,
        *,
        transcript: SessionTranscript | None = None,
    ) -> None:
        self._io = io
        self._transcript = transcript

    async def emit(self, event: ProductEvent) -> None:
        if self._transcript is not None:
            self._transcript.record("product_event", {"event": event.to_dict()})
        if isinstance(event, ProgressUpdated):
            if event.stage == "model":
                self._io.start_llm_text(event.run_id)
                self._io.dispatch(AssistantStarted(event.run_id, created_at=event.occurred_at))
            if event.stage == "capability" and event.capability_name:
                active = self._io.state.active
                self._io.dispatch(ToolStarted(
                    run_id=event.run_id,
                    tool_name=event.capability_name,
                    call_id=(
                        active.call_id
                        if active is not None and active.kind == "tool" else None
                    ),
                    activity="running",
                    created_at=event.occurred_at,
                ))
            elif event.stage != "model":
                self._io.dispatch(
                    CommandSucceeded(event.message)
                )
        elif isinstance(event, TextDelta):
            self._io.append_llm_text(event.run_id, event.text)
            self._io.dispatch(AssistantDelta(event.run_id, event.block_id, event.text))
        elif isinstance(event, ContextUsageUpdated):
            self._io.dispatch(ContextTelemetryUpdated(
                llm_call_index=event.llm_call_index,
                estimated_input_tokens=event.estimated_input_tokens,
                usable_input_tokens=event.usable_input_tokens,
                context_window_tokens=event.context_window_tokens,
                compaction_applied=event.compaction_applied,
            ))
            if event.compaction_applied:
                self._io.dispatch(CommandSucceeded(
                    "Context compacted: retained recent turns and governance facts.",
                    f"context-compacted:{event.run_id}:{event.llm_call_index}",
                ))
        elif isinstance(event, ToolInputStatus):
            if event.status == "collecting":
                self._io.dispatch(ToolPrepared(
                    event.run_id, event.call_id, event.tool_name,
                    created_at=event.occurred_at,
                ))
        elif isinstance(event, TurnCompleted):
            active = self._io.state.active
            if active is not None and active.kind == "assistant" and active.run_id == event.run_id:
                self._io.dispatch(AssistantCompleted(
                    event.run_id, active.content, block_id=active.block_id,
                    created_at=event.occurred_at,
                ))
            self._io.dispatch(UiTurnCompleted(event.run_id, event.status))
        elif isinstance(event, RetryWaitStarted):
            self._io.dispatch(CommandSucceeded(
                f"Model unavailable; retrying in {event.delay_seconds:g}s "
                f"(attempt {event.retry_number})."
            ))
        elif isinstance(event, UserInputRequested):
            self._io.dispatch(CommandSucceeded("Input required."))
        elif isinstance(event, ActionProgress):
            location = " / ".join(
                value
                for value in (event.batch_id, event.target_id, event.step_id)
                if value
            )
            suffix = f" ({location})" if location else ""
            if event.kind == "action_execution_started":
                self._io.dispatch(ToolStarted(
                    event.run_id, "prepared_action",
                    call_id=event.prepared_action_id,
                    activity="executing approved action",
                    created_at=event.occurred_at,
                ))
            elif event.kind == "action_step_started":
                action = "验证" if event.stage == "verification" else "写入"
                self._io.dispatch(ToolStarted(
                    event.run_id, "authorized_action_step",
                    call_id=event.step_id or event.prepared_action_id,
                    activity=f"{action}{suffix}", created_at=event.occurred_at,
                ))
            elif event.kind == "action_verification_completed":
                state = "通过" if event.assertion_passed else "失败"
                self._io.dispatch(CommandSucceeded(f"Verification {state}{suffix}"))
            elif event.kind == "action_execution_stopped":
                self._io.dispatch(ToolFailed(
                    event.run_id, "prepared_action",
                    call_id=event.prepared_action_id,
                    message=event.error_code or "Controlled execution stopped",
                    status="failed",
                    created_at=event.occurred_at,
                ))
            elif event.kind == "action_step_completed":
                self._io.dispatch(CommandSucceeded(f"Write step completed{suffix}"))
        elif isinstance(event, CapabilityCompleted):
            active = self._io.state.active
            call_id = event.call_id or (
                active.call_id if active is not None and active.kind == "tool" else None
            )
            summary = (
                f"Evidence: {', '.join(event.evidence_refs)}"
                if event.evidence_refs else ""
            )
            if event.status in {"completed", "success", "partial"}:
                self._io.dispatch(ToolCompleted(
                    event.run_id, event.capability_name, call_id=call_id,
                    summary=summary, status=event.status,
                    created_at=event.occurred_at,
                ))
            elif event.status == "cancelled":
                self._io.dispatch(ToolCancelled(
                    event.run_id, event.capability_name, call_id=call_id,
                    created_at=event.occurred_at,
                ))
            else:
                self._io.dispatch(ToolFailed(
                    event.run_id, event.capability_name, call_id=call_id,
                    message=summary or event.status,
                    status=event.status,
                    created_at=event.occurred_at,
                ))
