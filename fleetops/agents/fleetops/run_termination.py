"""Project expected runtime stops into one safe FleetOps product response."""

from __future__ import annotations

from fleetops.agents.fleetops.schemas import (
    FleetOpsResponse,
    FleetOpsResponseStatus,
    RemoteWriteState,
    RunTerminationPayload,
)
from fleetops.agents.fleetops.state import FleetOpsAgentState
from fleetops.tools.core.types import ToolConvergenceGroup, ToolStatus


def project_run_termination(
    state: FleetOpsAgentState,
    *,
    run_id: str,
    error_code: str,
) -> FleetOpsResponse:
    remote_write_state = _remote_write_state(state, error_code)
    remote_attempts = tuple(
        observation
        for observation in state.capability_observations
        if observation.convergence_group
        is ToolConvergenceGroup.REMOTE_EXECUTION
    )
    return FleetOpsResponse(
        status=FleetOpsResponseStatus.UNABLE_TO_COMPLETE,
        answer=_answer(error_code, run_id, remote_write_state),
        evidence_refs=state.evidence_refs,
        capability_observations=state.capability_observations,
        change_ledger=state.change_ledger,
        error_code=error_code,
        termination=RunTerminationPayload(
            run_id=run_id,
            prepared_action_created=(
                state.awaiting_interaction is not None
                or any(
                    observation.status in (ToolStatus.SUCCESS, ToolStatus.PARTIAL)
                    for observation in remote_attempts
                )
            ),
            remote_write_state=remote_write_state,
        ),
    )


def _remote_write_state(
    state: FleetOpsAgentState, error_code: str
) -> RemoteWriteState:
    if error_code == "remote_execution_unknown":
        return RemoteWriteState.UNKNOWN
    remote_operations = tuple(
        observation
        for observation in state.capability_observations
        if observation.convergence_group
        is ToolConvergenceGroup.REMOTE_EXECUTION
    )
    if (
        remote_operations
        and state.awaiting_interaction is None
        and remote_operations[-1].status in (ToolStatus.SUCCESS, ToolStatus.PARTIAL)
    ):
        return RemoteWriteState.COMPLETED
    return RemoteWriteState.NOT_STARTED


def _answer(
    error_code: str,
    run_id: str,
    remote_write_state: RemoteWriteState,
) -> str:
    if remote_write_state is RemoteWriteState.UNKNOWN:
        reason = (
            "远程动作结果未知，系统已停止后续执行并禁止自动重放；"
            "请先执行只读核验。"
        )
    elif error_code == "agent_stalled_on_tool_validation":
        reason = "工具参数在同一校验约束上连续失败，系统已安全停止。"
    elif error_code in {"budget_exceeded", "deadline_insufficient"}:
        reason = "本次运行因预算不足而安全停止，未继续启动新的模型调用。"
    elif error_code == "model_retry_exhausted":
        reason = "模型服务重试已耗尽，本次运行已安全停止。"
    elif error_code == "model_quota_exhausted":
        reason = (
            "当前模型服务的余额、套餐或调用配额不足。"
            "请在模型设置中检查账户余额、订阅与配额后再试；系统未自动重试。"
        )
    elif error_code == "model_authentication_failed":
        reason = (
            "当前模型的 API 凭证或服务端点认证失败。"
            "请在模型设置中检查 API Key、服务端点和模型访问权限后重试；系统未自动重试。"
        )
    elif error_code == "model_request_rejected":
        reason = "模型服务拒绝了本次请求；该错误不可重试，系统未重复发送相同请求。"
    elif error_code == "write_command_not_allowed":
        reason = "受控写计划被策略拒绝，系统已停止且未尝试替代写命令。"
    else:
        reason = "无法可靠完成当前请求，本次运行已安全停止。"
    return f"{reason}\n错误码：{error_code}\nRun ID：{run_id}"
