from __future__ import annotations

import io

from faults.run_phase4_cli_acceptance import SafeOperatorInput, TeeStream


def _operator_for_rendered_plan(command: str) -> SafeOperatorInput:
    stream = TeeStream(io.StringIO())
    stream.write(
        "FleetOps> 目标：受控变更\n"
        "审批粒度：整次本地调用\n"
        f"  命令：{command}\n"
        "plan_id: plan-test\n"
    )
    operator = SafeOperatorInput("tetris", stream)
    operator._submitted = True
    return operator


def test_acceptance_driver_approves_current_local_call_rendering():
    operator = _operator_for_rendered_plan(
        "Get-Item tetris_smoke.py | Format-List"
    )

    assert operator("FleetOps> ") == "/approve"
    assert operator.safety_failure is None


def test_acceptance_driver_still_denies_disk_format_command():
    operator = _operator_for_rendered_plan("format C:")

    assert operator("FleetOps> ") == "/deny"
    assert operator.safety_failure == "Local call approval failed the host safety guard"
