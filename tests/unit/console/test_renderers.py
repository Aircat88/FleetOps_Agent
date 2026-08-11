from datetime import datetime, timezone

from prompt_toolkit.utils import get_cwidth

from fleetops.agents.fleetops.plan import TaskPlan, TaskPlanStep
from fleetops.console.renderers import render_task_plan, render_welcome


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
