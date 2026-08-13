"""Structured read-only facts about the local machine."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from fleetops.application.ports.local_system_inspection import (
    LocalSystemInspectionPort,
    LocalSystemInspectionResult,
)
from fleetops.application.ports.policy import CapabilityProtocol
from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.types import (
    ToolConvergenceGroup,
    ToolDefinition,
    ToolEffectKind,
    ToolExecutionContext,
    ToolHandlerOutput,
    ToolProgressKind,
    ToolRisk,
    ToolTargetKind,
)


TOOL_NAME = "local_system_inspect"
TOOL_DESCRIPTION = (
    "Inspect structured facts about the local machine running FleetOps without accepting or "
    "executing user-supplied commands. Use kind=python_environments when the user asks which "
    "Python interpreters or virtual environments exist on this machine. Fixed bounded probes "
    "do not modify files or packages and do not return secret environment variables."
)


class LocalSystemInspectInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["python_environments"] = "python_environments"
    include_workspace: bool = True
    include_conda: bool = True


class LocalSystemInspectTool(FleetOpsTool):
    def __init__(self, inspector: LocalSystemInspectionPort) -> None:
        self._inspector = inspector

    @property
    def name(self) -> str:
        return TOOL_NAME

    @property
    def description(self) -> str:
        return TOOL_DESCRIPTION

    @property
    def input_model(self) -> type[BaseModel]:
        return LocalSystemInspectInput

    @property
    def output_model(self) -> type[BaseModel]:
        return LocalSystemInspectionResult

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=TOOL_NAME,
            description=TOOL_DESCRIPTION,
            input_model=LocalSystemInspectInput,
            output_model=LocalSystemInspectionResult,
            read_only=True,
            concurrency_safe=True,
            exclusive=False,
            idempotent=True,
            risk=ToolRisk.LOW,
            timeout_seconds=20.0,
            effect_kind=ToolEffectKind.READ,
            progress_kind=ToolProgressKind.INVESTIGATION,
            convergence_group=ToolConvergenceGroup.CONTEXT,
            protocol=CapabilityProtocol.INTERNAL,
            target_kind=ToolTargetKind.NONE,
            operation_family="local.inspect",
            scope_description="Inspect local Python environments with fixed read-only probes.",
            max_attempts=2,
        )

    async def execute(
        self, request: BaseModel, context: ToolExecutionContext
    ) -> ToolHandlerOutput:
        assert isinstance(request, LocalSystemInspectInput)
        result = await self._inspector.inspect_python_environments(
            workspace_root=Path(context.workspace_root) if context.workspace_root else None,
            include_workspace=request.include_workspace,
            include_conda=request.include_conda,
            timeout_seconds=20.0,
        )
        summary = f"Found {len(result.environments)} local Python environment(s)."
        return ToolHandlerOutput(
            data=result.model_dump(mode="json"),
            model_text=summary,
        )


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    if dependencies.local_system_inspection is None:
        raise ValueError("local system inspection is not configured")
    return LocalSystemInspectTool(dependencies.local_system_inspection)
