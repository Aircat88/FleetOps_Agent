from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict
import pytest

from tests.contract.phase6.draft_contracts import (
    ActionPreview,
    EffectDescriptor,
    ExecutionContext,
    InteractionIntent,
    Phase6Tool,
    PreparedOperation,
    ReconcileContext,
    ReconcileResult,
    ReplaySemantics,
    ToolContext,
    ToolDefinitionDraft,
    ToolExecutionResult,
    VerificationContract,
)


class MarkerInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: str


class WaitInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prompt: str


def verification_factory(_: BaseModel, __: ToolContext) -> VerificationContract:
    return VerificationContract(
        contract_id="contract-marker",
        required=True,
        owner="tool",
        method="read_marker",
        target_refs=("marker",),
        success_criteria={"equals_input": True},
        unavailable_policy="block",
    )


class SetMarkerTool:
    definition = ToolDefinitionDraft(
        name="set_marker",
        input_model=MarkerInput,
        read_only=False,
        concurrency_safe=False,
        may_suspend=False,
        verification_factory=verification_factory,
    )

    async def prepare(self, semantic_input: BaseModel, context: ToolContext) -> PreparedOperation:
        contract = verification_factory(semantic_input, context)
        return PreparedOperation(
            normalized_arguments=semantic_input.model_dump(mode="json"),
            resolved_targets=("marker",),
            effect=EffectDescriptor(effect_class="write", external_side_effect=True, reversible=True),
            preview=ActionPreview(kind="marker", summary="Set test marker", details={"value": semantic_input.model_dump()["value"]}),
            replay_semantics=ReplaySemantics.REPLAY_SAFE,
            verification_contract=contract,
        )

    async def execute(self, operation: PreparedOperation, context: ExecutionContext) -> ToolExecutionResult:
        return ToolExecutionResult(status="succeeded", data={"value": operation.normalized_arguments["value"]})

    async def reconcile(self, operation: PreparedOperation, context: ReconcileContext) -> ReconcileResult:
        return ReconcileResult(effect_state="known", result=ToolExecutionResult(status="succeeded", data={"value": operation.normalized_arguments["value"]}))


class WaitForValueTool:
    definition = ToolDefinitionDraft(
        name="wait_for_value",
        input_model=WaitInput,
        read_only=True,
        concurrency_safe=False,
        may_suspend=True,
        verification_factory=None,
    )

    async def prepare(self, semantic_input: BaseModel, context: ToolContext) -> InteractionIntent:
        return InteractionIntent(
            kind="user_input",
            prompt=semantic_input.model_dump()["prompt"],
            response_schema={"type": "object", "required": ["value"]},
            model_projection_fields=("value",),
        )

    async def execute(self, operation: PreparedOperation, context: ExecutionContext) -> ToolExecutionResult:
        raise AssertionError("A semantic interaction is completed by Runtime, not Handler dispatch")

    async def reconcile(self, operation: PreparedOperation, context: ReconcileContext) -> ReconcileResult:
        return ReconcileResult(effect_state="known", result=None)


def _validate_registration(tool: Phase6Tool) -> None:
    definition = tool.definition
    if not definition.read_only and definition.verification_factory is None:
        raise ValueError("side-effecting Tools require a verification factory")
    if definition.may_suspend and definition.concurrency_safe:
        raise ValueError("suspending Tools cannot be concurrency-safe")


def test_dynamic_effectful_and_suspending_tools_compile_against_frozen_stub() -> None:
    tools: tuple[Phase6Tool, ...] = (SetMarkerTool(), WaitForValueTool())
    for tool in tools:
        _validate_registration(tool)
    assert [tool.definition.name for tool in tools] == ["set_marker", "wait_for_value"]


def test_side_effecting_tool_without_verification_is_rejected_at_registration() -> None:
    broken = SetMarkerTool()
    broken.definition = broken.definition.model_copy(update={"verification_factory": None})
    with pytest.raises(ValueError, match="verification factory"):
        _validate_registration(broken)


def test_synthetic_tool_names_do_not_appear_in_product_loop_or_prompt() -> None:
    root = Path(__file__).resolve().parents[3]
    paths = (
        root / "fleetops" / "agents" / "fleetops" / "agent_loop.py",
        root / "fleetops" / "agents" / "fleetops" / "nodes.py",
        root / "fleetops" / "agents" / "fleetops" / "workflow.py",
        root / "fleetops" / "agents" / "fleetops" / "prompts.py",
    )
    source = "\n".join(
        path.read_text(encoding="utf-8") for path in paths if path.exists()
    )
    assert "set_marker" not in source
    assert "wait_for_value" not in source
    assert "verified_write" not in source
