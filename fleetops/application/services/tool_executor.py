"""Trusted Handler execution with bounded timeout, retry, and concurrency."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
import time

from pydantic import ValidationError

from fleetops.agent_runtime.events import RuntimeEventType
from fleetops.agent_runtime.run_context import RunContext
from fleetops.agent_runtime.tools.invoker import (
    ToolExecutionContext,
    ToolHandler,
    ToolHandlerOutput,
    TransportError,
)
from fleetops.agent_runtime.tools.types import (
    ToolErrorCategory,
    ToolErrorInfo,
    ToolExecutionRequest,
    ToolStatus,
    ToolTiming,
)


class ToolExecutionStatus(StrEnum):
    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class ToolExecutionOutcome:
    status: ToolExecutionStatus
    output: ToolHandlerOutput | None
    error: ToolErrorInfo | None
    timing: ToolTiming

    def __post_init__(self) -> None:
        if self.status is ToolExecutionStatus.SUCCESS and (
            self.output is None or self.error is not None
        ):
            raise ValueError("successful execution requires output and no error")
        if self.status is ToolExecutionStatus.FAILED and self.error is None:
            raise ValueError("failed execution requires an error")
        if self.status is ToolExecutionStatus.PARTIAL and self.output is None:
            raise ValueError("partial execution requires usable output")


async def _await_with_timeout(
    awaitable: Awaitable[ToolHandlerOutput], timeout: float
) -> tuple[bool, ToolHandlerOutput | None]:
    task = asyncio.create_task(awaitable)
    done, _ = await asyncio.wait({task}, timeout=timeout)
    if task in done:
        return True, task.result()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    return False, None


class ToolExecutor:
    def __init__(
        self,
        handlers: Mapping[str, ToolHandler],
        max_concurrent_tools: int,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if max_concurrent_tools <= 0:
            raise ValueError("max_concurrent_tools must be positive")
        self._handlers = dict(handlers)
        self._semaphore = asyncio.Semaphore(max_concurrent_tools)
        self._clock = clock
        self._sleep = sleep

    @property
    def handler_names(self) -> tuple[str, ...]:
        return tuple(sorted(self._handlers))

    async def execute(
        self, request: ToolExecutionRequest, run: RunContext
    ) -> ToolExecutionOutcome:
        async with self._semaphore:
            return await self._execute(request, run)

    async def _execute(
        self, request: ToolExecutionRequest, run: RunContext
    ) -> ToolExecutionOutcome:
        definition = request.definition
        handler = self._handlers.get(definition.name)
        if handler is None:
            return ToolExecutionOutcome(
                ToolExecutionStatus.FAILED,
                None,
                ToolErrorInfo(
                    "handler_not_found",
                    ToolErrorCategory.INTERNAL,
                    "Tool handler is not configured",
                    False,
                ),
                ToolTiming(0),
            )

        started = self._clock()
        last_error: ToolErrorInfo | None = None
        attempts_used = 0
        for attempt in range(1, definition.max_attempts + 1):
            attempts_used = attempt
            run.cancellation.raise_if_cancelled()
            run.budget.check_wall_time()
            await run.events.emit(
                RuntimeEventType.TOOL_STARTED,
                {
                    "tool_name": definition.name,
                    "target_ids": list(request.target_ids),
                    "attempt": attempt,
                },
            )
            execution = ToolExecutionContext(
                run_id=run.run_id,
                actor_id=run.actor_id,
                environment_id=run.spec.environment_id,
                target_ids=request.target_ids,
                attempt=attempt,
            )
            try:
                completed, output = await _await_with_timeout(
                    handler(request.input, execution), definition.timeout_seconds
                )
                if not completed:
                    last_error = ToolErrorInfo(
                        "tool_timeout",
                        ToolErrorCategory.TIMEOUT,
                        "Tool execution timed out",
                        True,
                    )
                    if self._can_retry(definition, attempt, last_error):
                        await self._backoff(attempt, run)
                        continue
                    return self._failed(last_error, started, attempts_used)

                assert output is not None
                validated = definition.output_model.model_validate(output.data)
                normalized = validated.model_dump(mode="json")
                normalized_output = replace(output, data=normalized)
                if any(
                    item.status is ToolStatus.DENIED
                    for item in normalized_output.target_results
                ):
                    return self._failed(
                        ToolErrorInfo(
                            "handler_returned_denied",
                            ToolErrorCategory.INTERNAL,
                            "Tool handler returned a governance-only status",
                            False,
                        ),
                        started,
                        attempts_used,
                    )
                status, aggregate_error = self._aggregate(normalized_output)
                timing = self._timing(started, attempts_used)
                return ToolExecutionOutcome(
                    status=status,
                    output=normalized_output,
                    error=aggregate_error,
                    timing=timing,
                )
            except asyncio.CancelledError:
                raise
            except TransportError as exc:
                last_error = ToolErrorInfo(
                    "transport_error",
                    ToolErrorCategory.TRANSPORT,
                    exc.safe_message,
                    True,
                )
                if self._can_retry(definition, attempt, last_error):
                    await self._backoff(attempt, run)
                    continue
                return self._failed(last_error, started, attempts_used)
            except ValidationError:
                return self._failed(
                    ToolErrorInfo(
                        "output_validation_failed",
                        ToolErrorCategory.INTERNAL,
                        "Tool output failed schema validation",
                        False,
                    ),
                    started,
                    attempts_used,
                )
            except Exception:
                return self._failed(
                    ToolErrorInfo(
                        "handler_internal_error",
                        ToolErrorCategory.INTERNAL,
                        "Tool handler failed",
                        False,
                    ),
                    started,
                    attempts_used,
                )

        assert last_error is not None
        return self._failed(last_error, started, attempts_used)

    def _aggregate(
        self, output: ToolHandlerOutput
    ) -> tuple[ToolExecutionStatus, ToolErrorInfo | None]:
        results = output.target_results
        if not results or all(item.status is ToolStatus.SUCCESS for item in results):
            return ToolExecutionStatus.SUCCESS, None
        usable = any(
            item.status in (ToolStatus.SUCCESS, ToolStatus.PARTIAL) for item in results
        )
        if usable:
            return (
                ToolExecutionStatus.PARTIAL,
                ToolErrorInfo(
                    "partial_targets",
                    ToolErrorCategory.REMOTE_EXECUTION,
                    "Tool completed with partial target results",
                    False,
                ),
            )
        return (
            ToolExecutionStatus.FAILED,
            ToolErrorInfo(
                "all_targets_failed",
                ToolErrorCategory.REMOTE_EXECUTION,
                "Tool failed for all targets",
                False,
            ),
        )

    @staticmethod
    def _can_retry(definition, attempt: int, error: ToolErrorInfo) -> bool:
        return (
            definition.read_only
            and definition.idempotent
            and error.retryable
            and error.category
            in (ToolErrorCategory.TIMEOUT, ToolErrorCategory.TRANSPORT)
            and attempt < definition.max_attempts
        )

    async def _backoff(self, attempt: int, run: RunContext) -> None:
        run.cancellation.raise_if_cancelled()
        run.budget.check_wall_time()
        delay = 0.2 if attempt == 1 else 0.5
        await self._sleep(delay)
        run.cancellation.raise_if_cancelled()
        run.budget.check_wall_time()

    def _timing(self, started: float, attempts: int) -> ToolTiming:
        return ToolTiming(
            duration_ms=max(0, int((self._clock() - started) * 1000)),
            attempts=attempts,
        )

    def _failed(
        self, error: ToolErrorInfo, started: float, attempts: int
    ) -> ToolExecutionOutcome:
        return ToolExecutionOutcome(
            ToolExecutionStatus.FAILED,
            None,
            error,
            self._timing(started, attempts),
        )

    async def execute_batch(
        self,
        requests: Sequence[ToolExecutionRequest],
        run: RunContext,
    ) -> tuple[ToolExecutionOutcome, ...]:
        frozen = tuple(requests)
        seen_targets: set[str] = set()
        concurrent = True
        for request in frozen:
            definition = request.definition
            if not (
                definition.read_only
                and definition.concurrency_safe
                and not definition.exclusive
            ) or seen_targets.intersection(request.target_ids):
                concurrent = False
                break
            seen_targets.update(request.target_ids)
        if concurrent:
            return tuple(await asyncio.gather(*(self.execute(item, run) for item in frozen)))
        results = []
        for item in frozen:
            results.append(await self.execute(item, run))
        return tuple(results)
