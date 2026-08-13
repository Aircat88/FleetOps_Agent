"""Minimal base class implemented by every model-visible Tool."""

from abc import ABC, abstractmethod
from typing import ClassVar

from pydantic import BaseModel

from fleetops.tools.core.types import (
    PreparedOperation,
    ReconcileContext,
    ReconcileResult,
    ToolDefinition,
    ToolExecutionContext,
    ToolHandlerOutput,
    ToolPrepareContext,
)
from fleetops.application.services.interaction_service import InteractionIntent
from fleetops.application.services.prepared_action_service import (
    ActionPreview,
    EffectDescriptor,
)
from fleetops.llm.types import LLMToolSpec


class FleetOpsTool(ABC):
    name: ClassVar[str]
    description: ClassVar[str]
    input_model: ClassVar[type[BaseModel]]
    output_model: ClassVar[type[BaseModel]]

    @abstractmethod
    def get_definition(self) -> ToolDefinition: ...

    def get_llm_spec(self) -> LLMToolSpec:
        return self.get_definition().to_llm_spec()

    async def prepare(
        self,
        request: BaseModel,
        context: ToolPrepareContext,
    ) -> PreparedOperation | InteractionIntent:
        definition = self.get_definition()
        contract = (
            definition.verification_factory(request, context)
            if definition.verification_factory is not None
            else None
        )
        return PreparedOperation(
            normalized_arguments=request.model_dump(mode="json"),
            resolved_targets=context.resolved_targets,
            effect=EffectDescriptor(
                effect_class=definition.effect_kind.value,
                external_side_effect=(
                    not definition.read_only
                    or definition.effect_mode.value == "dynamic"
                ),
                reversible=definition.operation_family.startswith("workspace."),
            ),
            preview=ActionPreview(
                kind=definition.operation_family,
                summary=definition.scope_description or definition.description,
                details={"arguments": request.model_dump(mode="json")},
            ),
            replay_semantics=definition.replay_semantics,
            verification_contract=contract,
        )

    @abstractmethod
    async def execute(
        self,
        request: BaseModel,
        context: ToolExecutionContext,
    ) -> ToolHandlerOutput: ...

    async def reconcile(
        self,
        operation: PreparedOperation,
        context: ReconcileContext,
    ) -> ReconcileResult:
        del operation, context
        return ReconcileResult(effect_state="unknown")
