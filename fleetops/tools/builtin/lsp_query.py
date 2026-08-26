"""Model-visible semantic query Tool for configured local language servers."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from fleetops.application.ports.lsp import LspError, LspPort, LspQuery
from fleetops.application.ports.workspace import WorkspacePort
from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.types import (
    RepairOwner,
    RetryPolicy,
    ToolConvergenceGroup,
    ToolDefinition,
    ToolEffectKind,
    ToolErrorCategory,
    ToolErrorInfo,
    ToolExecutionContext,
    ToolHandlerOutput,
    ToolProgressKind,
    ToolRisk,
    ToolStatus,
    ToolTargetKind,
)
from fleetops.tools.prompts.lsp import DESCRIPTION


TOOL_NAME = "lsp_query"


class LspQueryInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["definition", "references", "hover", "document_symbol", "workspace_symbol"]
    path: str | None = Field(default=None, min_length=1, max_length=4096)
    line: int | None = Field(default=None, ge=1)
    character: int | None = Field(default=None, ge=0)
    query: str | None = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def validate_shape(self) -> "LspQueryInput":
        positioned = {"definition", "references", "hover"}
        if self.operation in positioned and (not self.path or self.line is None or self.character is None):
            raise ValueError("definition, references, and hover require path, line, and character")
        if self.operation == "document_symbol" and not self.path:
            raise ValueError("document_symbol requires path")
        if self.operation == "workspace_symbol" and self.path is not None:
            raise ValueError("workspace_symbol does not accept a path")
        return self


class LspLocationOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    line: int
    character: int
    end_line: int | None = None
    end_character: int | None = None
    name: str | None = None
    kind: str | None = None
    detail: str | None = None


class LspQueryOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: str
    locations: tuple[LspLocationOutput, ...] = ()
    hover: str | None = None
    truncated: bool = False


class LspQueryTool(FleetOpsTool):
    name = TOOL_NAME
    description = DESCRIPTION
    input_model = LspQueryInput
    output_model = LspQueryOutput

    def __init__(self, workspace: WorkspacePort, lsp: LspPort, *, max_source_bytes: int) -> None:
        self._workspace = workspace
        self._lsp = lsp
        self._max_source_bytes = max_source_bytes

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name, description=self.description, input_model=self.input_model,
            output_model=self.output_model, read_only=True, concurrency_safe=True,
            exclusive=False, idempotent=True, risk=ToolRisk.LOW, timeout_seconds=70,
            effect_kind=ToolEffectKind.READ, progress_kind=ToolProgressKind.WORKSPACE,
            convergence_group=ToolConvergenceGroup.CONTEXT, target_kind=ToolTargetKind.NONE,
            operation_family="workspace.lsp", scope_description="one Python or TypeScript semantic query",
            authority_owner="lsp_manager", max_attempts=2,
        )

    async def execute(self, request: BaseModel, context: ToolExecutionContext) -> ToolHandlerOutput:
        assert isinstance(request, LspQueryInput)
        content = None
        if request.path:
            try:
                raw = await self._workspace.read_bytes(request.path, byte_limit=self._max_source_bytes)
                content = raw.content.decode("utf-8")
            except UnicodeDecodeError:
                return self._failed("lsp_source_not_utf8", "LSP currently requires a UTF-8 source file")
            except ValueError:
                return self._failed("lsp_source_too_large", "Source file exceeds the LSP byte limit")
        try:
            result = await self._lsp.query(LspQuery(
                operation=request.operation, workspace_root=context.workspace_root or str(self._workspace.root),
                path=request.path, content=content, line=request.line,
                character=request.character, query=request.query,
            ))
        except LspError as exc:
            return self._failed(exc.code, exc.safe_message, retryable=exc.retryable)
        output = LspQueryOutput(
            operation=request.operation,
            locations=tuple(LspLocationOutput(
                path=item.path, line=item.line, character=item.character,
                end_line=item.end_line, end_character=item.end_character,
                name=item.name, kind=item.kind, detail=item.detail,
            ) for item in result.locations),
            hover=result.hover, truncated=result.truncated,
        )
        text = result.hover or "\n".join(
            f"{item.path}:{item.line}:{item.character}{' ' + item.name if item.name else ''}"
            for item in result.locations
        ) or "No semantic result."
        return ToolHandlerOutput(data=output.model_dump(mode="json"), model_text=text, status=ToolStatus.SUCCESS)

    @staticmethod
    def _failed(code: str, message: str, *, retryable: bool = False) -> ToolHandlerOutput:
        return ToolHandlerOutput(
            data={}, model_text=message, status=ToolStatus.FAILED,
            error=ToolErrorInfo(
                code, ToolErrorCategory.INTERNAL, message,
                failed_precondition="lsp_capability_available",
                repair_owner=RepairOwner.RUNTIME if retryable else RepairOwner.USER,
                retry_policy=RetryPolicy.RUNTIME_BOUNDED if retryable else RetryPolicy.AFTER_USER_ACTION,
                required_change=("Wait for the language server to recover." if retryable else "Install or configure the required local language server."),
            ),
        )


def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    if dependencies.workspace is None or dependencies.lsp is None:
        raise ValueError("LSP dependencies are not configured")
    return LspQueryTool(dependencies.workspace, dependencies.lsp, max_source_bytes=dependencies.lsp_max_source_bytes)
