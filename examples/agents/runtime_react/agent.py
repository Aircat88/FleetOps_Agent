"""Stateless teaching Agent backed entirely by the FleetOps Runtime."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from fleetops.agent_runtime.agent import AgentDescriptor
from fleetops.agent_runtime.run_context import RunContext
from fleetops.agent_runtime.runtime import AgentRuntime
from fleetops.agent_runtime.tools.types import ToolDefinition
from fleetops.agent_runtime.workflow.definition import WorkflowDefinition
from fleetops.agent_runtime.workflow.types import RunOutcome, RuntimeConfigurationError
from fleetops.llm.types import LLMMessage, LLMRole

from examples.agents.runtime_react.prompts import PROMPT_VERSION
from examples.agents.runtime_react.schemas import ReactChatRequest
from examples.agents.runtime_react.state import RuntimeReActState
from examples.agents.runtime_react.workflow import build_runtime_react_workflow

AGENT_ID = "example.runtime-react"
AGENT_VERSION = "v1"


@dataclass(frozen=True, slots=True)
class RuntimeReActAgent:
    runtime: AgentRuntime
    workflow: WorkflowDefinition[RuntimeReActState]
    tool_names: tuple[str, ...]

    @classmethod
    def create(
        cls,
        runtime: AgentRuntime,
        tool_definitions: Iterable[ToolDefinition] = (),
    ) -> RuntimeReActAgent:
        definitions = tuple(sorted(tool_definitions, key=lambda item: item.name))
        names = tuple(item.name for item in definitions)
        if len(set(names)) != len(names):
            raise ValueError("RuntimeReActAgent tool definitions must be unique")
        tool_specs = tuple(item.to_llm_spec() for item in definitions)
        return cls(
            runtime=runtime,
            workflow=build_runtime_react_workflow(tool_specs),
            tool_names=names,
        )

    @property
    def descriptor(self) -> AgentDescriptor:
        return AgentDescriptor(
            agent_id=AGENT_ID,
            name="Runtime ReAct Example",
            version=AGENT_VERSION,
            description="Educational Reason/Act loop driven by WorkflowRunner",
        )

    def _validate_admission(
        self, request: ReactChatRequest, context: RunContext
    ) -> None:
        spec = context.spec
        descriptor = self.descriptor
        if (spec.agent_id, spec.agent_version) != (
            descriptor.agent_id,
            descriptor.version,
        ):
            raise RuntimeConfigurationError("agent snapshot does not match RunSpec")
        if request.environment_id != spec.environment_id:
            raise RuntimeConfigurationError(
                "request environment does not match RunSpec"
            )
        if spec.prompt_version != PROMPT_VERSION:
            raise RuntimeConfigurationError("prompt snapshot does not match RunSpec")
        if spec.tool_names != self.tool_names:
            raise RuntimeConfigurationError("tool snapshot does not match Agent")
        if self.tool_names and not self.runtime.llm.capabilities.tool_calling:
            raise RuntimeConfigurationError(
                "configured model does not support tool calling"
            )

    async def run(
        self,
        request: ReactChatRequest,
        context: RunContext,
    ) -> RunOutcome[RuntimeReActState]:
        self._validate_admission(request, context)
        history = tuple(
            LLMMessage(role=LLMRole(turn.role), content=turn.content)
            for turn in request.history
        )
        initial_state = RuntimeReActState(
            query=request.query,
            environment_id=request.environment_id,
            messages=history
            + (LLMMessage(role=LLMRole.USER, content=request.query),),
        )
        return await self.runtime.run_workflow(
            self.workflow, initial_state, context
        )

