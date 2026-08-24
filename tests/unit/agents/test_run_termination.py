from fleetops.agents.fleetops.run_termination import project_run_termination
from fleetops.agents.fleetops.state import FleetOpsAgentState


def _state() -> FleetOpsAgentState:
    return FleetOpsAgentState(query="hi", environment_id="test", messages=())


def test_quota_termination_tells_user_to_check_billing_or_quota():
    response = project_run_termination(
        _state(), run_id="run-1", error_code="model_quota_exhausted"
    )

    assert "余额、套餐或调用配额不足" in response.answer
    assert "model_quota_exhausted" in response.answer


def test_authentication_termination_tells_user_to_check_model_configuration():
    response = project_run_termination(
        _state(), run_id="run-1", error_code="model_authentication_failed"
    )

    assert "API 凭证或服务端点认证失败" in response.answer
    assert "model_authentication_failed" in response.answer
