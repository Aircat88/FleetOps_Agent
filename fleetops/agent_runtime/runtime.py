"""Composition facade that runs one frozen workflow with governed dependencies."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass
from typing import Mapping, TypeVar

from fleetops.agent_runtime.run_context import RunContext
from fleetops.agent_runtime.workflow.definition import WorkflowDefinition
from fleetops.agent_runtime.workflow.node import NodeContext
from fleetops.agent_runtime.workflow.runner import WorkflowRunner
from fleetops.agent_runtime.workflow.types import (
    RunOutcome,
    RuntimeConfigurationError,
)
from fleetops.llm.client import LLMClient
from fleetops.llm.types import LLMRequest, LLMResponse
from fleetops.llm.retry import LLMRetryPolicy

StateT = TypeVar("StateT")


@dataclass(frozen=True, slots=True)
class AgentRuntime:
    runner: WorkflowRunner | None
    llm: LLMClient
    llm_retry: LLMRetryPolicy = LLMRetryPolicy()
    min_llm_start_seconds: float = 15.0
    finalization_reserve_seconds: float = 2.0
    provider_timeout_seconds: float = 60.0
    llm_clients: Mapping[str, LLMClient] | None = None

    def llm_for(self, model_id: str) -> LLMClient:
        clients = self.llm_clients if self.llm_clients is not None else {self.llm.model_id: self.llm}
        try:
            return clients[model_id]
        except KeyError as exc:
            raise RuntimeConfigurationError("model snapshot is not registered") from exc

    def _validate_admission(
        self, definition: WorkflowDefinition[StateT], context: RunContext
    ) -> None:
        spec = context.spec
        if (spec.workflow_id, spec.workflow_version) != (
            definition.workflow_id,
            definition.version,
        ):
            raise RuntimeConfigurationError("workflow snapshot does not match RunSpec")
        self.llm_for(spec.model_id)

    async def run_workflow(
        self,
        definition: WorkflowDefinition[StateT],
        initial_state: StateT,
        context: RunContext,
    ) -> RunOutcome[StateT]:
        self._validate_admission(definition, context)
        node_context = NodeContext(
            run=context,
            _llm=self.llm_for(context.spec.model_id),
            _llm_retry=self.llm_retry,
            min_llm_start_seconds=self.min_llm_start_seconds,
            finalization_reserve_seconds=self.finalization_reserve_seconds,
            provider_timeout_seconds=self.provider_timeout_seconds,
        )
        if self.runner is None:
            raise RuntimeConfigurationError("workflow runner is not configured")
        workflow_task = asyncio.create_task(
            self.runner.run(definition, initial_state, node_context)
        )
        cancel_waiter = asyncio.create_task(context.cancellation.wait())
        try:
            done, _ = await asyncio.wait(
                {workflow_task, cancel_waiter},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if workflow_task in done:
                cancel_waiter.cancel()
                with suppress(asyncio.CancelledError):
                    await cancel_waiter
                return workflow_task.result()

            workflow_task.cancel()
            try:
                await workflow_task
            finally:
                if not cancel_waiter.done():
                    cancel_waiter.cancel()
                    with suppress(asyncio.CancelledError):
                        await cancel_waiter
            raise asyncio.CancelledError
        except asyncio.CancelledError:
            if not workflow_task.done():
                workflow_task.cancel()
            if not cancel_waiter.done():
                cancel_waiter.cancel()
            await asyncio.gather(
                workflow_task, cancel_waiter, return_exceptions=True
            )
            raise

    async def call_model(
        self, request: LLMRequest, context: RunContext
    ) -> LLMResponse:
        """Use the governed Provider boundary without selecting a product route."""

        node_context = NodeContext(
            run=context,
            _llm=self.llm_for(context.spec.model_id),
            _llm_retry=self.llm_retry,
            min_llm_start_seconds=self.min_llm_start_seconds,
            finalization_reserve_seconds=self.finalization_reserve_seconds,
            provider_timeout_seconds=self.provider_timeout_seconds,
        )
        model_task = asyncio.create_task(node_context.call_llm(request))
        cancel_waiter = asyncio.create_task(context.cancellation.wait())
        try:
            done, _ = await asyncio.wait(
                {model_task, cancel_waiter},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if model_task in done:
                cancel_waiter.cancel()
                with suppress(asyncio.CancelledError):
                    await cancel_waiter
                return model_task.result()
            model_task.cancel()
            await asyncio.gather(model_task, return_exceptions=True)
            raise asyncio.CancelledError
        except asyncio.CancelledError:
            if not model_task.done():
                model_task.cancel()
            if not cancel_waiter.done():
                cancel_waiter.cancel()
            await asyncio.gather(
                model_task, cancel_waiter, return_exceptions=True
            )
            raise
