"""The only workflow execution loop in FleetOps."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import TypeVar

from fleetops.agent_runtime.budgets import (
    BudgetExceeded,
    DeadlineInsufficient,
    ModelRetryExhausted,
    ModelRequestRejected,
)
from fleetops.agent_runtime.events import RuntimeEventType
from fleetops.agent_runtime.workflow.definition import WorkflowDefinition
from fleetops.agent_runtime.workflow.node import NodeContext, WorkflowNode
from fleetops.agent_runtime.workflow.types import (
    END,
    NodeResult,
    RunOutcome,
    RunStatus,
    UnknownRouteError,
)

StateT = TypeVar("StateT")


async def _run_node_with_wall_budget(
    node: WorkflowNode[StateT],
    state: StateT,
    context: NodeContext,
) -> NodeResult[StateT]:
    remaining = context.run.budget.remaining_wall_seconds()
    task = asyncio.create_task(node.run(state, context))
    try:
        done, _ = await asyncio.wait({task}, timeout=remaining)
    except asyncio.CancelledError:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        raise
    if task in done:
        return task.result()
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task
    elapsed = context.run.budget.snapshot().elapsed_seconds
    raise BudgetExceeded(
        "wall_seconds", context.run.budget.limits.max_wall_seconds, elapsed
    )


class WorkflowRunner:
    async def run(
        self,
        definition: WorkflowDefinition[StateT],
        initial_state: StateT,
        node_context: NodeContext,
    ) -> RunOutcome[StateT]:
        run = node_context.run
        current = definition.entry_node
        state = initial_state
        last_node: str | None = None
        try:
            run.cancellation.raise_if_cancelled()
            await run.events.emit(
                RuntimeEventType.RUN_STARTED,
                {
                    "workflow_id": definition.workflow_id,
                    "workflow_version": definition.version,
                },
            )
            while current != END:
                run.cancellation.raise_if_cancelled()
                run.budget.check_wall_time()
                run.budget.consume_step()
                last_node = current
                await run.events.emit(
                    RuntimeEventType.NODE_STARTED,
                    {"node": current},
                )
                result = await _run_node_with_wall_budget(
                    definition.nodes[current], state, node_context
                )
                run.budget.check_wall_time()
                state = result.state
                await run.events.emit(
                    RuntimeEventType.NODE_COMPLETED,
                    {
                        "node": current,
                        "route": result.route,
                        "metadata": dict(result.metadata),
                    },
                )
                key = (current, result.route)
                if key not in definition.routes:
                    raise UnknownRouteError(current, result.route)
                current = definition.routes[key]

            await run.events.emit(
                RuntimeEventType.RUN_COMPLETED,
                {
                    "last_node": last_node,
                    "host_access": (
                        {
                            "actor_id": run.actor_id,
                            "project_id": run.project_access.project_id,
                            "session_id": run.project_access.session_id,
                            "environment_id": run.project_access.environment_id,
                            "workspace_root": run.project_access.workspace_root,
                            "scope_revision": run.project_access.scope_revision,
                        }
                        if run.project_access is not None else None
                    ),
                },
            )
            return RunOutcome(
                status=RunStatus.COMPLETED,
                state=state,
                last_node=last_node,
                error_code=None,
                error_message=None,
                budget=run.budget.snapshot(),
            )
        except asyncio.CancelledError:
            await run.events.emit(
                RuntimeEventType.RUN_CANCELLED,
                {"last_node": last_node},
            )
            raise
        except BudgetExceeded as exc:
            await run.events.emit(
                RuntimeEventType.BUDGET_EXCEEDED,
                {
                    "dimension": exc.dimension,
                    "limit": exc.limit,
                    "used": exc.used,
                },
            )
            return RunOutcome(
                status=RunStatus.BUDGET_EXCEEDED,
                state=state,
                last_node=last_node,
                error_code="budget_exceeded",
                error_message=f"Budget exceeded: {exc.dimension}",
                budget=run.budget.snapshot(),
            )
        except DeadlineInsufficient:
            await run.events.emit(
                RuntimeEventType.DEADLINE_INSUFFICIENT,
                {"last_node": last_node},
            )
            return RunOutcome(
                status=RunStatus.DEADLINE_INSUFFICIENT,
                state=state,
                last_node=last_node,
                error_code="deadline_insufficient",
                error_message="Insufficient time to start another model call",
                budget=run.budget.snapshot(),
            )
        except ModelRequestRejected as exc:
            await run.events.emit(
                RuntimeEventType.MODEL_REQUEST_REJECTED,
                {
                    "error_code": exc.error_code,
                    "category": exc.category,
                    "last_node": last_node,
                },
            )
            return RunOutcome(
                status=RunStatus.MODEL_REQUEST_REJECTED,
                state=state,
                last_node=last_node,
                error_code=exc.error_code,
                error_message=exc.safe_message,
                budget=run.budget.snapshot(),
            )
        except ModelRetryExhausted:
            await run.events.emit(
                RuntimeEventType.MODEL_RETRY_EXHAUSTED,
                {"error_code": "model_retry_exhausted", "last_node": last_node},
            )
            return RunOutcome(
                status=RunStatus.MODEL_RETRY_EXHAUSTED,
                state=state,
                last_node=last_node,
                error_code="model_retry_exhausted",
                error_message="Model provider retries were exhausted",
                budget=run.budget.snapshot(),
            )
        except Exception as exc:
            error_code = (
                "unknown_route"
                if isinstance(exc, UnknownRouteError)
                else "workflow_failed"
            )
            failure_payload = {
                "error_code": error_code,
                "last_node": last_node,
                "exception_type": type(exc).__name__,
            }
            errors = getattr(exc, "errors", None)
            if callable(errors):
                failure_payload["validation_issues"] = [
                    {
                        "location": [str(part) for part in item.get("loc", ())],
                        "type": str(item.get("type", "validation_error")),
                    }
                    for item in errors(include_input=False)[:5]
                ]
            elif isinstance(exc, (AttributeError, TypeError)):
                failure_payload["exception_detail"] = str(exc)[:256]
            await run.events.emit(
                RuntimeEventType.RUN_FAILED,
                failure_payload,
            )
            return RunOutcome(
                status=RunStatus.FAILED,
                state=state,
                last_node=last_node,
                error_code=error_code,
                error_message=(
                    str(exc)
                    if isinstance(exc, UnknownRouteError)
                    else "Workflow execution failed"
                ),
                budget=run.budget.snapshot(),
            )
