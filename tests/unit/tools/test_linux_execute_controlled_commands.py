from __future__ import annotations

from copy import deepcopy

import pytest
from pydantic import ValidationError

from fleetops.tools.builtin.linux_execute_controlled_commands import (
    ExecuteControlledCommandsInput,
    render_controlled_command,
)


def plan_payload() -> dict:
    def batch(batch_id: str, target_id: str) -> dict:
        return {
            "batch_id": batch_id,
            "target_ids": [target_id],
            "write_steps": [{
                "step_id": f"write-{target_id}", "target_id": target_id,
                "command": {
                    "executable": "/usr/bin/supervisorctl",
                    "argv": ["-c", "/run/fleetops/supervisord.conf", "restart", "order-service"],
                    "elevation": "none",
                },
                "timeout_seconds": 10, "purpose": "restart service",
                "expected_effect": "service receives restart",
            }],
            "verification_steps": [{
                "kind": "command", "step_id": f"verify-{target_id}",
                "target_id": target_id,
                "argv": ["pgrep", "-f", "/opt/fleetops-demo/app.py"],
                "timeout_seconds": 5, "purpose": "verify process",
                "assertion": {"expected_exit_status": 0},
            }],
        }
    return {
        "goal": "restore order-service", "summary": "restart after canary",
        "service_id": "order-service", "target_ids": ["app-01", "app-02"],
        "expected_impact": "brief interruption",
        "batches": [batch("canary", "app-01"), batch("remaining", "app-02")],
    }


def test_schema_freezes_complete_canary_plan():
    value = ExecuteControlledCommandsInput.model_validate(plan_payload())
    assert value.batches[0].target_ids == ("app-01",)
    assert tuple(target for batch in value.batches for target in batch.target_ids) == value.target_ids


def test_old_free_form_write_command_is_rejected():
    payload = plan_payload()
    payload["batches"][0]["write_steps"][0]["command"] = "rm -rf /tmp/x"
    with pytest.raises(ValidationError):
        ExecuteControlledCommandsInput.model_validate(payload)


def test_step_result_verification_requires_same_target_write():
    payload = deepcopy(plan_payload())
    step = payload["batches"][0]["verification_steps"][0]
    step.clear()
    step.update({
        "kind": "step_result", "step_id": "verify-result",
        "target_id": "app-01", "source_step_id": "write-app-02",
        "purpose": "verify result", "assertion": {"expected_exit_status": 0},
    })
    with pytest.raises(ValidationError, match="same target"):
        ExecuteControlledCommandsInput.model_validate(payload)


def test_sudo_rendering_is_noninteractive_and_shell_safe():
    rendered = render_controlled_command(
        "/usr/bin/systemctl", ("restart", "order service"), "sudo_non_interactive"
    )
    assert rendered.startswith("sudo -n ")
    assert "'order service'" in rendered


def test_duplicate_step_ids_and_non_canary_first_batch_are_rejected():
    duplicate = deepcopy(plan_payload())
    duplicate["batches"][1]["write_steps"][0]["step_id"] = "write-app-01"
    with pytest.raises(ValidationError, match="globally unique"):
        ExecuteControlledCommandsInput.model_validate(duplicate)

    broad = deepcopy(plan_payload())
    broad["batches"][0]["target_ids"] = ["app-01", "app-02"]
    with pytest.raises(ValidationError, match="canary"):
        ExecuteControlledCommandsInput.model_validate(broad)
