"""Strict red tests that become implementation gates in Batches 1-6."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def _source(paths: tuple[Path, ...]) -> str:
    return "\n".join(path.read_text(encoding="utf-8") for path in paths if path.exists())


def test_product_reason_and_loop_contain_no_tool_names_or_business_error_routes() -> None:
    source = _source(
        (
            ROOT / "fleetops" / "agents" / "fleetops" / "agent_loop.py",
            ROOT / "fleetops" / "agents" / "fleetops" / "nodes.py",
            ROOT / "fleetops" / "agents" / "fleetops" / "workflow.py",
        )
    )
    forbidden = (
        "task_plan_revision_required",
        "fleetops_present_plan",
        "_RECOVERABLE_REPLAN_ERRORS",
        "READ_ONLY_INVESTIGATION_LIMIT",
        "REQUEST_TASK_PLAN",
        "RESUME_TASK_PLAN",
        "AWAIT_PLAN_APPROVAL",
    )
    assert source
    assert not any(value in source for value in forbidden)


def test_fleetops_product_bootstrap_no_longer_depends_on_workflow_runner() -> None:
    source = _source(
        (
            ROOT / "fleetops" / "agents" / "fleetops" / "agent.py",
            ROOT / "fleetops" / "bootstrap" / "runtime.py",
            ROOT / "fleetops" / "bootstrap" / "application.py",
        )
    )
    assert "WorkflowRunner" not in source
    assert "from fleetops.agent_runtime.workflow import" not in source


def test_task_plan_is_absent_from_the_active_authorization_chain() -> None:
    source = _source(
        (
            ROOT / "fleetops" / "tools" / "core" / "runtime.py",
            ROOT / "fleetops" / "agents" / "fleetops" / "permission.py",
            ROOT / "fleetops" / "agents" / "fleetops" / "session_store.py",
            ROOT / "fleetops" / "agents" / "fleetops" / "persistent_session_service.py",
        )
    )
    assert "TaskPlan" not in source
    assert "compare_plan_materials" not in source
    assert "REPLAN" not in source


def test_plan_submission_tool_and_model_owned_revision_are_removed() -> None:
    tool = ROOT / "fleetops" / "tools" / "builtin" / "fleetops_present_plan.py"
    config = (ROOT / "config" / "agents" / "fleetops.yaml").read_text(encoding="utf-8")
    assert not tool.exists()
    assert "fleetops_present_plan" not in config


def test_tool_handlers_no_longer_return_product_routing_directives() -> None:
    source = _source(tuple((ROOT / "fleetops" / "tools").rglob("*.py")))
    assert "ToolDirective" not in source
    assert "directive_payload" not in source


def test_session_and_console_have_one_interaction_waiting_state() -> None:
    source = _source(
        (
            ROOT / "fleetops" / "agents" / "fleetops" / "session_store.py",
            ROOT / "fleetops" / "agents" / "fleetops" / "state.py",
            ROOT / "fleetops" / "console" / "session.py",
        )
    )
    forbidden = (
        "AWAITING_PLAN_APPROVAL",
        "AWAITING_EFFECT_APPROVAL",
        "AWAITING_USER_INPUT",
        "_pending_task_plan",
        "_pending_approval",
        "awaiting_plan",
        "approved_plan",
    )
    assert not any(value in source for value in forbidden)
    assert "AWAITING_INTERACTION" in source


def test_compaction_protects_unresolved_identity_not_a_named_tool() -> None:
    source = _source(
        (
            ROOT / "fleetops" / "context" / "compaction.py",
            ROOT / "fleetops" / "config" / "context.py",
            ROOT / "fleetops" / "agents" / "fleetops" / "message_history.py",
        )
    )
    assert "fleetops_present_plan" not in source
    assert "protected_tools" not in source
    assert "protected_call_ids" in source


def test_production_tool_contract_exposes_prepare_execute_reconcile() -> None:
    from fleetops.tools.core.base import FleetOpsTool

    assert hasattr(FleetOpsTool, "prepare")
    assert hasattr(FleetOpsTool, "execute")
    assert hasattr(FleetOpsTool, "reconcile")


def test_effectful_tool_definition_requires_verification_factory() -> None:
    from fleetops.tools.core.types import ToolDefinition

    assert "verification_factory" in ToolDefinition.__dataclass_fields__
    assert "replay_semantics" in ToolDefinition.__dataclass_fields__


def test_completion_is_a_structured_agent_boundary_contract() -> None:
    from fleetops.agents.fleetops.completion import CompletionGate, CompletionProposal

    assert CompletionProposal.model_config.get("extra") == "forbid"
    assert callable(CompletionGate)


def test_failure_domains_are_separate_and_retryable_boolean_is_retired() -> None:
    from fleetops.tools.core import types

    assert hasattr(types, "ProviderFailure")
    assert hasattr(types, "ToolFailure")
    assert hasattr(types, "RuntimeFailure")
    assert "retryable" not in types.ToolErrorInfo.__dataclass_fields__


def test_dispatch_phase_replaces_dispatch_started_boolean() -> None:
    from fleetops.agents.fleetops.tool_calls import ToolCallRecord

    assert "dispatch_phase" in ToolCallRecord.__dataclass_fields__
    assert "dispatch_started" not in ToolCallRecord.__dataclass_fields__


def test_production_task_record_tool_replaces_plan_authorization_tool() -> None:
    from fleetops.agents.fleetops.plan import UpdateTaskRecordInput
    from fleetops.tools.builtin.update_task_record import UpdateTaskRecordTool

    assert not (ROOT / "fleetops" / "tools" / "builtin" / "fleetops_present_plan.py").exists()
    assert set(UpdateTaskRecordInput.model_fields) == {"goal", "steps"}
    assert UpdateTaskRecordTool.name == "update_task_record"


def test_task_record_is_projected_as_semantic_context_not_authorization() -> None:
    source = (ROOT / "fleetops" / "agents" / "fleetops" / "agent_loop.py").read_text(
        encoding="utf-8"
    )
    assert "Current optional task record (semantic context only; it grants no permission)" in source
    assert "task_record.content.model_dump_json()" in source
