from datetime import datetime, timezone

from prompt_toolkit.utils import get_cwidth

from fleetops.agents.fleetops.plan import TaskPlan, TaskPlanStep
from fleetops.console.renderers import render_entry, render_task_plan, render_welcome
from fleetops.console.view_model import ScrollbackEntry, ScrollbackEntryKind


def _task_plan() -> TaskPlan:
    return TaskPlan(
        plan_id="plan-1",
        session_id="session-1",
        revision=2,
        goal="Validate order input",
        workspace_root="D:/work/order-service",
        steps=(
            TaskPlanStep(
                step_id="inspect",
                title="Inspect validation",
                operation_family="workspace_read",
                files=("src/order.py",),
                verification="Identify the missing invalid-input case",
            ),
            TaskPlanStep(
                step_id="test",
                title="Run targeted tests",
                operation_family="local_command",
                known_command="pytest tests/test_order.py",
                effect_class="execute",
                verification="Targeted test passes",
                requires_effect_approval=True,
            ),
        ),
        created_at=datetime.now(timezone.utc),
    )


def test_welcome_is_responsive_and_never_overflows():
    for width in (50, 63, 64, 79, 80, 119, 120, 149, 150):
        rendered = render_welcome(
            workspace="D:/CodexWorkSpace/FleetOps_Agent",
            model="deepseek-v4-pro",
            environment="demo",
            mode="approval_required",
            width=width,
        )
        assert all(get_cwidth(line) <= width for line in rendered.splitlines())
        assert (" _____" not in rendered) is (width < 64)


def test_task_plan_is_a_checklist_and_hides_technical_ids_by_default():
    plan = _task_plan()
    rendered = render_task_plan(plan)
    assert "PLAN REVIEW" in rendered
    assert "1. [ ] Inspect validation" in rendered
    assert "approval required" in rendered
    assert plan.plan_id not in rendered
    assert plan.content_hash not in rendered
    assert plan.plan_id in render_task_plan(plan, details=True)


def test_assistant_message_is_never_truncated_by_tool_output_limits():
    tail = "final-tail-marker"
    content = "\n".join(f"assistant line {index}" for index in range(250)) + "\n" + tail
    rendered = render_entry(ScrollbackEntry(
        entry_id="assistant-long",
        kind=ScrollbackEntryKind.ASSISTANT,
        content=content,
    ), width=100)

    assert tail in rendered
    assert "output truncated" not in rendered


def test_tool_product_statuses_use_truthful_terminal_marks():
    for status in ("completed", "success", "partial"):
        rendered = render_entry(ScrollbackEntry(
            entry_id=f"tool-{status}",
            kind=ScrollbackEntryKind.TOOL,
            content="done",
            title="create_file",
            details={"status": status},
        ))
        assert rendered.startswith("✓")

    for status in ("failed", "denied", "cancelled"):
        rendered = render_entry(ScrollbackEntry(
            entry_id=f"tool-{status}",
            kind=ScrollbackEntryKind.TOOL,
            content="not done",
            title="create_file",
            details={"status": status},
        ))
        assert rendered.startswith("×")
