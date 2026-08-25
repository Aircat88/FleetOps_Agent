"""Model-facing Memory tools.  All reads/writes go through MemoryService."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from fleetops.application.services.memory_service import MemoryService, MemoryServiceError
from fleetops.agent_runtime.events import RuntimeEventType
from fleetops.domain.memory import MemoryKind, MemoryScope, content_digest
from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.types import (
    ToolConvergenceGroup, ToolDefinition, ToolEffectKind, ToolExecutionContext,
    ToolHandlerOutput, ToolPrepareContext, ToolProgressKind, ToolRisk, ToolStatus, ToolTargetKind,
    ToolErrorCategory, ToolErrorInfo, RetryPolicy, RepairOwner,
    ToolVerification, PreparedOperation,
)
from fleetops.application.services.verification_service import VerificationContract


class SearchMemoryInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    query: str = Field(min_length=1, max_length=512)
    limit: int = Field(default=5, ge=1, le=5)


class SearchMemoryOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    results: tuple[dict[str, Any], ...]


class ReadMemoryInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    memory_id: str = Field(min_length=8, max_length=128)


class ReadMemoryOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    memory_id: str
    revision_id: str
    title: str
    content: str
    applicable_conditions: str
    kind: str
    scope: str
    citation: str | None = None


class ProposeMemoryInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: MemoryKind
    title: str = Field(min_length=1, max_length=256)
    content: str = Field(min_length=1, max_length=16 * 1024)
    applicable_conditions: str = Field(default="", max_length=2048)
    scope: MemoryScope = MemoryScope.PROJECT
    reason: str = Field(default="", max_length=1024)
    source_ids: tuple[str, ...] = Field(min_length=1, max_length=16)


class ProposeMemoryOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    candidate_id: str
    status: str
    revision: int
    content_hash: str
    message: str


def _failure(exc: MemoryServiceError) -> ToolHandlerOutput:
    return ToolHandlerOutput(
        data={}, model_text=exc.safe_message, status=ToolStatus.FAILED,
        error=ToolErrorInfo(
            code=exc.code, category=ToolErrorCategory.PERMISSION if exc.code in {"memory_disabled", "memory_scope_denied"} else ToolErrorCategory.INTERNAL,
            safe_message=exc.safe_message, repair_owner=RepairOwner.USER,
            retry_policy=RetryPolicy.AFTER_USER_ACTION,
        ),
    )


def _access(context: ToolExecutionContext):
    if "memory" in context.disabled_plugin_ids:
        raise MemoryServiceError("memory_disabled", "Memory is disabled for this turn.")
    if context.project_access is None:
        raise MemoryServiceError("memory_scope_denied", "Memory requires a trusted project session.")
    return context.project_access


def _proposal_verification(request: BaseModel, context: ToolPrepareContext) -> VerificationContract:
    assert isinstance(request, ProposeMemoryInput)
    digest = content_digest(
        title=request.title, content=request.content,
        conditions=request.applicable_conditions, kind=request.kind,
    )
    return VerificationContract(
        contract_id=f"memory-candidate:{digest}", required=True, owner="tool",
        method="pending_candidate_hash", target_refs=(digest,),
        success_criteria={"status": "pending", "content_hash": digest},
        unavailable_policy="block",
    )


class SearchMemoryTool(FleetOpsTool):
    name = "search_memory"
    description = "Search confirmed historical memory relevant to the current project or your private preferences."
    input_model = SearchMemoryInput
    output_model = SearchMemoryOutput

    def __init__(self, service: MemoryService) -> None:
        self._service = service

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(name=self.name, description=self.description, input_model=self.input_model, output_model=self.output_model, read_only=True, concurrency_safe=True, exclusive=False, idempotent=True, risk=ToolRisk.LOW, timeout_seconds=5, effect_kind=ToolEffectKind.READ, progress_kind=ToolProgressKind.INVESTIGATION, convergence_group=ToolConvergenceGroup.CONTEXT, target_kind=ToolTargetKind.NONE, operation_family="memory.search", scope_description="confirmed memory in the trusted session scope", authority_owner="memory_service")

    async def execute(self, request: BaseModel, context: ToolExecutionContext) -> ToolHandlerOutput:
        try:
            assert isinstance(request, SearchMemoryInput)
            results = await self._service.search(_access(context), request.query, limit=request.limit)
            output = SearchMemoryOutput(results=tuple({"memory_id": item.memory_id, "revision_id": item.revision_id, "title": item.title, "summary": item.content[:240], "kind": item.kind.value, "scope": item.scope.value, "citation": item.citation, "historical": True} for item in results))
            text = "\n".join(f"[{item.scope.value}] {item.title} ({item.memory_id}): {item.content[:240]}" for item in results) or "No confirmed memories matched."
            return ToolHandlerOutput(data=output.model_dump(mode="json"), model_text=text, status=ToolStatus.SUCCESS)
        except MemoryServiceError as exc:
            return _failure(exc)


class ReadMemoryTool(FleetOpsTool):
    name = "read_memory"
    description = "Read one confirmed historical memory after scope authorization."
    input_model = ReadMemoryInput
    output_model = ReadMemoryOutput

    def __init__(self, service: MemoryService) -> None:
        self._service = service

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(name=self.name, description=self.description, input_model=self.input_model, output_model=self.output_model, read_only=True, concurrency_safe=True, exclusive=False, idempotent=True, risk=ToolRisk.LOW, timeout_seconds=5, effect_kind=ToolEffectKind.READ, progress_kind=ToolProgressKind.INVESTIGATION, convergence_group=ToolConvergenceGroup.CONTEXT, target_kind=ToolTargetKind.NONE, operation_family="memory.read", scope_description="one confirmed memory revision", authority_owner="memory_service")

    async def execute(self, request: BaseModel, context: ToolExecutionContext) -> ToolHandlerOutput:
        try:
            assert isinstance(request, ReadMemoryInput)
            item = await self._service.read(_access(context), request.memory_id)
            output = ReadMemoryOutput(memory_id=item.memory_id, revision_id=item.revision_id, title=item.title, content=item.content, applicable_conditions=item.applicable_conditions, kind=item.kind.value, scope=item.scope.value, citation=item.sources[0].citation if item.sources else None)
            return ToolHandlerOutput(data=output.model_dump(mode="json"), model_text=f"Historical memory (not current fact): {item.title}\n{item.content}", status=ToolStatus.SUCCESS)
        except MemoryServiceError as exc:
            return _failure(exc)


class ProposeMemoryTool(FleetOpsTool):
    name = "propose_memory"
    description = "Propose a bounded memory candidate for user review; this never creates a confirmed record."
    input_model = ProposeMemoryInput
    output_model = ProposeMemoryOutput

    def __init__(self, service: MemoryService) -> None:
        self._service = service

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(name=self.name, description=self.description, input_model=self.input_model, output_model=self.output_model, read_only=False, concurrency_safe=False, exclusive=True, idempotent=False, risk=ToolRisk.LOW, timeout_seconds=5, effect_kind=ToolEffectKind.WRITE, progress_kind=ToolProgressKind.INVESTIGATION, convergence_group=ToolConvergenceGroup.CONTEXT, target_kind=ToolTargetKind.NONE, operation_family="memory.propose", scope_description="create a pending candidate for user approval", authority_owner="memory_service", verification_factory=_proposal_verification)

    async def prepare(
        self, request: BaseModel, context: ToolPrepareContext
    ) -> PreparedOperation:
        operation = await super().prepare(request, context)
        assert isinstance(operation, PreparedOperation)
        return operation.model_copy(update={
            "effect": operation.effect.model_copy(
                update={"external_side_effect": False}
            )
        })

    async def execute(self, request: BaseModel, context: ToolExecutionContext) -> ToolHandlerOutput:
        try:
            assert isinstance(request, ProposeMemoryInput)
            candidate = await self._service.propose(_access(context), kind=request.kind, title=request.title, content=request.content, applicable_conditions=request.applicable_conditions, source_ids=request.source_ids, suggested_scope=request.scope, proposed_by="agent", reason=request.reason)
            if context.events is not None:
                await context.events.emit(RuntimeEventType.MEMORY_CANDIDATE_PROPOSED, {
                    "candidate_id": candidate.candidate_id,
                    "title": candidate.title,
                    "status": candidate.status.value,
                    "source_message_ids": list(request.source_ids),
                    "host_access": {
                        "actor_id": _access(context).actor_id,
                        "project_id": _access(context).project_id,
                        "session_id": _access(context).session_id,
                        "environment_id": _access(context).environment_id,
                        "workspace_root": _access(context).workspace_root,
                        "scope_revision": _access(context).scope_revision,
                    },
                })
            output = ProposeMemoryOutput(candidate_id=candidate.candidate_id, status=candidate.status.value, revision=candidate.revision, content_hash=candidate.content_hash, message="Candidate created; user confirmation is required before retrieval.")
            return ToolHandlerOutput(data=output.model_dump(mode="json"), model_text=f"Proposed memory candidate {candidate.candidate_id}; awaiting user approval.", status=ToolStatus.SUCCESS, verification=ToolVerification("passed", "A pending candidate with the requested content hash was persisted for user review."))
        except MemoryServiceError as exc:
            return _failure(exc)
