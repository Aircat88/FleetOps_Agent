from __future__ import annotations

from datetime import datetime, timezone
import json

import pytest
from pydantic import BaseModel, ConfigDict

from fleetops.agent_runtime.run_context import RunSpec
from fleetops.agent_runtime.runtime import AgentRuntime
from fleetops.agent_runtime.workflow.runner import WorkflowRunner
from fleetops.agent_runtime.workflow.types import RunStatus, RuntimeConfigurationError
from fleetops.agents.fleetops.agent import AGENT_ID, AGENT_VERSION, FleetOpsAgent
from fleetops.agents.fleetops.context import FleetOpsContextAssembler
from fleetops.agents.fleetops.plan import TaskPlan, TaskPlanStatus, TaskPlanStep
from fleetops.agents.fleetops.prompts import PROMPT_VERSION
from fleetops.agents.fleetops.schemas import (
    CapabilityObservation,
    FleetOpsRequest,
    FleetOpsResponseStatus,
    ToolErrorPayload,
)
from fleetops.agents.fleetops.state import FleetOpsAgentState
from fleetops.agents.fleetops.workflow import WORKFLOW_ID, WORKFLOW_VERSION
from fleetops.config.context import ContextSettings
from fleetops.llm.types import (
    FinishReason,
    LLMResponse,
    LLMMessage,
    LLMRole,
    LLMToolCall,
    ModelCapabilities,
    TokenUsage,
)
from fleetops.llm.errors import LLMCallError, LLMErrorCategory, LLMErrorInfo
from fleetops.testing.fake_llm import FakeLLM
from fleetops.testing.fake_tool import FakeToolRuntime
from fleetops.tools.core.base import FleetOpsTool
from fleetops.tools.core.registry import ToolRegistry
from fleetops.tools.core.types import (
    ToolCallIntent,
    ToolDefinition,
    ToolDirective,
    ToolErrorCategory,
    ToolErrorInfo,
    ToolExecutionContext,
    ToolHandlerOutcome,
    ToolOutcome,
    ToolResult,
    ToolRisk,
    ToolStatus,
    ToolTargetKind,
    ToolValidationIssue,
    UserInputRequest,
    ToolConvergenceGroup,
    ToolEffectKind,
    ToolProgressKind,
)
from tests.conftest import make_context


class EmptyInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class EmptyOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class LookupTool(FleetOpsTool):
    name = "test_lookup"
    description = "Return a trusted test observation for workflow contract tests."
    input_model = EmptyInput
    output_model = EmptyOutput
    effect_kind = ToolEffectKind.READ
    progress_kind = ToolProgressKind.NONE
    convergence_group = ToolConvergenceGroup.DEFAULT

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name,
            description=self.description,
            input_model=self.input_model,
            output_model=self.output_model,
            read_only=True,
            concurrency_safe=True,
            exclusive=False,
            idempotent=True,
            risk=ToolRisk.LOW,
            timeout_seconds=1,
            effect_kind=self.effect_kind,
            progress_kind=self.progress_kind,
            convergence_group=self.convergence_group,
            target_kind=ToolTargetKind.NONE,
        )

    async def execute(
        self, request: BaseModel, context: ToolExecutionContext
    ) -> ToolHandlerOutcome:
        raise AssertionError("FakeToolRuntime owns execution in these node tests")


class ChangeTool(LookupTool):
    name = "test_change"
    description = "Apply one governed test change for workflow contract tests."

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name,
            description=self.description,
            input_model=self.input_model,
            output_model=self.output_model,
            read_only=False,
            concurrency_safe=False,
            exclusive=True,
            idempotent=False,
            risk=ToolRisk.HIGH,
            timeout_seconds=1,
            target_kind=ToolTargetKind.NONE,
        )


class PresentPlanTool(LookupTool):
    name = "fleetops_present_plan"
    description = "Present a governed TaskPlan for approval."


class ReadOnlyCommandsTool(LookupTool):
    name = "linux_execute_readonly_commands"
    progress_kind = ToolProgressKind.INVESTIGATION
    convergence_group = ToolConvergenceGroup.REMOTE_EXECUTION


def registry(tool: FleetOpsTool | None = None) -> ToolRegistry:
    value = ToolRegistry()
    value.register(tool or LookupTool())
    return value.freeze()


def registry_with(*tools: FleetOpsTool) -> ToolRegistry:
    value = ToolRegistry()
    for tool in tools:
        value.register(tool)
    return value.freeze()


def llm_response(
    *, text: str | None = None, tool_calls: tuple[LLMToolCall, ...] = ()
) -> LLMResponse:
    return LLMResponse(
        text=text,
        tool_calls=tool_calls,
        usage=TokenUsage(input_tokens=10, output_tokens=5, total_tokens=15),
        finish_reason=FinishReason.TOOL_CALLS if tool_calls else FinishReason.STOP,
        model="fake-model",
        latency_ms=1,
    )


def capabilities() -> ModelCapabilities:
    return ModelCapabilities(True, False, False, None)


def spec(names: tuple[str, ...]) -> RunSpec:
    return RunSpec(
        agent_id=AGENT_ID,
        agent_version=AGENT_VERSION,
        workflow_id=WORKFLOW_ID,
        workflow_version=WORKFLOW_VERSION,
        environment_id="demo",
        model_id="fake-model",
        tool_names=names,
        prompt_version=PROMPT_VERSION,
        policy_version="test-policy-v1",
    )


def make_agent(
    llm: FakeLLM,
    runtime: FakeToolRuntime,
    *,
    tool_registry: ToolRegistry | None = None,
) -> FleetOpsAgent:
    tools = tool_registry or registry()
    return FleetOpsAgent.create(
        runtime=AgentRuntime(WorkflowRunner(), llm),
        tools=runtime,
        tool_names=tools.snapshot().names,
        tool_registry=tools,
        assembler=FleetOpsContextAssembler(ContextSettings()),
    )


@pytest.mark.asyncio
async def test_direct_answer_exposes_only_registry_specs():
    llm = FakeLLM([llm_response(text="answer")], capabilities=capabilities())
    agent = make_agent(llm, FakeToolRuntime([]))
    context, _ = make_context(spec=spec(agent.tool_names), run_id="direct")

    outcome = await agent.run(
        FleetOpsRequest(query="question", environment_id="demo"), context
    )

    assert outcome.status is RunStatus.COMPLETED
    assert outcome.state.response.status is FleetOpsResponseStatus.ANSWERED
    assert tuple(tool.name for tool in llm.requests[0].tools) == ("test_lookup",)


@pytest.mark.asyncio
async def test_non_retryable_model_rejection_is_not_reported_as_retry_exhaustion():
    failure = LLMCallError(LLMErrorInfo(
        category=LLMErrorCategory.INVALID_REQUEST,
        safe_message="Model provider rejected the request",
        retryable=False,
        status_code=400,
    ))
    llm = FakeLLM([failure], capabilities=capabilities())
    agent = make_agent(llm, FakeToolRuntime([]))
    context, _ = make_context(spec=spec(agent.tool_names), run_id="model-rejected")

    outcome = await agent.run(
        FleetOpsRequest(query="question", environment_id="demo"), context
    )

    assert outcome.status is RunStatus.MODEL_REQUEST_REJECTED
    assert outcome.state.response.status is FleetOpsResponseStatus.UNABLE_TO_COMPLETE
    assert outcome.state.response.error_code == "model_request_rejected"
    assert "不可重试" in outcome.state.response.answer
    assert len(llm.requests) == 1


@pytest.mark.asyncio
async def test_tool_call_and_result_enter_history_before_next_reasoning():
    call = LLMToolCall(id="call-1", name="test_lookup", arguments_json="{}")
    llm = FakeLLM(
        [llm_response(tool_calls=(call,)), llm_response(text="evidence-based answer")],
        capabilities=capabilities(),
    )
    agent = make_agent(llm, FakeToolRuntime([ToolResult.success("observed")]))
    context, _ = make_context(spec=spec(agent.tool_names), run_id="tool-loop")

    outcome = await agent.run(
        FleetOpsRequest(query="inspect", environment_id="demo"), context
    )

    assert [message.role.value for message in outcome.state.messages] == [
        "user", "assistant", "tool", "assistant"
    ]
    assert llm.requests[1].messages[-1].role.value == "tool"
    assert json.loads(llm.requests[1].messages[-1].content)["directive"] == "continue_reasoning"


@pytest.mark.asyncio
async def test_generic_await_directive_pauses_without_tool_name_branch():
    call = LLMToolCall(id="call-ask", name="test_lookup", arguments_json="{}")
    request = UserInputRequest(question="Which environment?")
    llm = FakeLLM([llm_response(tool_calls=(call,))], capabilities=capabilities())
    agent = make_agent(
        llm,
        FakeToolRuntime(
            [
                ToolOutcome(
                    ToolResult.success("waiting"),
                    ToolDirective.AWAIT_USER_INPUT,
                    request,
                )
            ]
        ),
    )
    context, _ = make_context(spec=spec(agent.tool_names), run_id="await")

    outcome = await agent.run(
        FleetOpsRequest(query="inspect", environment_id="demo"), context
    )

    assert outcome.state.response.status is FleetOpsResponseStatus.NEEDS_USER_INPUT
    assert outcome.state.awaiting_user_input == request
    assert outcome.state.messages[-1].role.value == "tool"


@pytest.mark.asyncio
async def test_admission_rejects_tool_snapshot_mismatch():
    llm = FakeLLM([llm_response(text="unused")], capabilities=capabilities())
    agent = make_agent(llm, FakeToolRuntime([]))
    context, _ = make_context(spec=spec(()), run_id="mismatch")
    with pytest.raises(RuntimeConfigurationError):
        await agent.run(
            FleetOpsRequest(query="question", environment_id="demo"), context
        )


def validation_failure() -> ToolResult:
    return ToolResult.failed(
        ToolErrorInfo(
            code="invalid_arguments",
            category=ToolErrorCategory.VALIDATION,
            safe_message="Tool arguments failed validation",
            retryable=True,
            issues=(
                ToolValidationIssue(
                    code="plan_step_id_not_unique",
                    path=("batches",),
                    message="step_id must be globally unique",
                    correction="Give every step a distinct ID.",
                ),
            ),
        )
    )


@pytest.mark.asyncio
async def test_duplicate_failed_call_is_not_reexecuted():
    first = LLMToolCall(
        id="call-1", name="test_lookup", arguments_json='{"value":1}'
    )
    duplicate = LLMToolCall(
        id="call-2", name="test_lookup", arguments_json='{"value":1}'
    )
    llm = FakeLLM(
        [
            llm_response(tool_calls=(first,)),
            llm_response(tool_calls=(duplicate,)),
            llm_response(text="stopped retrying the same call"),
        ],
        capabilities=capabilities(),
    )
    tools = FakeToolRuntime([validation_failure()])
    agent = make_agent(llm, tools)
    context, _ = make_context(spec=spec(agent.tool_names), run_id="duplicate")

    outcome = await agent.run(
        FleetOpsRequest(query="inspect", environment_id="demo"), context
    )

    assert len(tools.calls) == 1
    assert outcome.state.capability_observations[-1].error.code == (
        "duplicate_failed_tool_call"
    )
    duplicate_payload = json.loads(outcome.state.messages[-2].content)
    assert duplicate_payload["error"]["code"] == "duplicate_failed_tool_call"


@pytest.mark.asyncio
async def test_three_semantically_equal_failures_stop_before_fourth_model_call():
    calls = tuple(
        LLMToolCall(
            id=f"call-{index}",
            name="test_lookup",
            arguments_json=json.dumps({"value": index}),
        )
        for index in range(1, 4)
    )
    llm = FakeLLM(
        [llm_response(tool_calls=(call,)) for call in calls],
        capabilities=capabilities(),
    )
    tools = FakeToolRuntime([validation_failure() for _ in calls])
    agent = make_agent(llm, tools)
    context, _ = make_context(spec=spec(agent.tool_names), run_id="stalled")

    outcome = await agent.run(
        FleetOpsRequest(query="inspect", environment_id="demo"), context
    )

    assert len(llm.requests) == 3
    assert len(tools.calls) == 3
    assert outcome.state.response.status is FleetOpsResponseStatus.UNABLE_TO_COMPLETE
    assert outcome.state.response.error_code == "agent_stalled_on_tool_validation"
    assert outcome.state.response.termination.remote_write_state.value == "not_started"


@pytest.mark.asyncio
async def test_write_policy_denial_stops_before_another_model_call():
    call = LLMToolCall(id="call-denied", name="test_change", arguments_json="{}")
    denied = ToolResult.denied(
        ToolErrorInfo(
            code="write_command_not_allowed",
            category=ToolErrorCategory.PERMISSION,
            safe_message="Write command is not allowed",
            retryable=False,
        )
    )
    llm = FakeLLM(
        [llm_response(tool_calls=(call,))],
        capabilities=capabilities(),
    )
    tools = FakeToolRuntime([denied])
    agent = make_agent(llm, tools, tool_registry=registry(ChangeTool()))
    context, _ = make_context(spec=spec(agent.tool_names), run_id="policy-denied")

    outcome = await agent.run(
        FleetOpsRequest(query="change", environment_id="demo"), context
    )

    assert len(llm.requests) == 1
    assert len(tools.calls) == 1
    assert outcome.state.response.status is FleetOpsResponseStatus.UNABLE_TO_COMPLETE
    assert outcome.state.response.error_code == "write_command_not_allowed"


@pytest.mark.asyncio
async def test_missing_task_plan_returns_control_to_model_for_plan_submission():
    write = LLMToolCall(id="write-first", name="test_change", arguments_json="{}")
    present = LLMToolCall(
        id="present-plan", name="fleetops_present_plan", arguments_json="{}"
    )
    plan = TaskPlan(
        plan_id="plan-create-file",
        session_id="session-1",
        revision=1,
        goal="Create test01.md",
        workspace_root="D:/workspace",
        steps=(TaskPlanStep(
            step_id="create",
            title="Create test01.md",
            operation_family="test_change",
            files=("test01.md",),
            verification="Confirm test01.md exists",
        ),),
        created_at=datetime.now(timezone.utc),
    )
    missing_plan = ToolResult.denied(ToolErrorInfo(
        code="task_plan_revision_required",
        category=ToolErrorCategory.PERMISSION,
        safe_message="A TaskPlan must be proposed first",
        retryable=True,
    ))
    llm = FakeLLM(
        [llm_response(tool_calls=(write,)), llm_response(tool_calls=(present,))],
        capabilities=capabilities(),
    )
    tools = FakeToolRuntime([
        missing_plan,
        ToolOutcome(
            ToolResult.success("TaskPlan proposed"),
            ToolDirective.AWAIT_PLAN_APPROVAL,
            plan,
        ),
    ])
    agent = make_agent(
        llm,
        tools,
        tool_registry=registry_with(ChangeTool(), PresentPlanTool()),
    )
    context, _ = make_context(spec=spec(agent.tool_names), run_id="replan")

    outcome = await agent.run(
        FleetOpsRequest(query="Create test01.md", environment_id="demo"), context
    )

    assert len(llm.requests) == 2
    assert llm.requests[1].tool_choice == "auto"
    assert [tool.name for tool in llm.requests[1].tools] == [
        "fleetops_present_plan"
    ]
    assert [call[0].tool_name for call in tools.calls] == [
        "test_change", "fleetops_present_plan"
    ]
    assert outcome.state.response.status is FleetOpsResponseStatus.NEEDS_PLAN_APPROVAL
    assert outcome.state.response.task_plan == plan


@pytest.mark.asyncio
async def test_replan_gate_rejects_text_without_plan_tool_call():
    write = LLMToolCall(id="write-first", name="test_change", arguments_json="{}")
    missing_plan = ToolResult.denied(ToolErrorInfo(
        code="task_plan_revision_required",
        category=ToolErrorCategory.PERMISSION,
        safe_message="A TaskPlan must be proposed first",
        retryable=True,
    ))
    llm = FakeLLM(
        [
            llm_response(tool_calls=(write,)),
            llm_response(text="I will create a plan later."),
        ],
        capabilities=capabilities(),
    )
    agent = make_agent(
        llm,
        FakeToolRuntime([missing_plan]),
        tool_registry=registry_with(ChangeTool(), PresentPlanTool()),
    )
    context, _ = make_context(spec=spec(agent.tool_names), run_id="replan-text")

    outcome = await agent.run(
        FleetOpsRequest(query="Create test01.md", environment_id="demo"), context
    )

    assert llm.requests[1].tool_choice == "auto"
    assert [tool.name for tool in llm.requests[1].tools] == [
        "fleetops_present_plan"
    ]
    assert outcome.state.response.status is FleetOpsResponseStatus.UNABLE_TO_COMPLETE
    assert outcome.state.response.error_code == "task_plan_tool_required"


@pytest.mark.asyncio
async def test_approved_plan_dispatches_frozen_call_before_reasoning():
    plan = TaskPlan(
        plan_id="plan-create-file",
        session_id="session-1",
        revision=1,
        goal="Create test01.md",
        workspace_root="D:/workspace",
        steps=(TaskPlanStep(
            step_id="create",
            title="Create test01.md",
            operation_family="test_change",
            files=("test01.md",),
            verification="Confirm test01.md exists",
        ),),
        created_at=datetime.now(timezone.utc),
    )
    call = LLMToolCall(
        id="write-before-plan", name="test_change", arguments_json="{}"
    )
    llm = FakeLLM(
        [llm_response(text="Created test01.md")], capabilities=capabilities()
    )
    tools = FakeToolRuntime([ToolResult.success("created")])
    agent = make_agent(
        llm,
        tools,
        tool_registry=registry_with(ChangeTool(), PresentPlanTool()),
    )
    context, _ = make_context(spec=spec(agent.tool_names), run_id="approved-plan")
    state = FleetOpsAgentState(
        query="Create test01.md",
        environment_id="demo",
        workspace_root="D:/workspace",
        messages=(
            LLMMessage(role=LLMRole.USER, content="Create test01.md"),
            LLMMessage(role=LLMRole.ASSISTANT, tool_calls=(call,)),
        ),
        pending_tool_calls=(call,),
        approved_plan=plan.model_copy(
            update={"status": TaskPlanStatus.APPROVED}
        ),
    )

    outcome = await agent._run_state(state, context)

    assert len(llm.requests) == 1
    assert tools.calls[0][0] == ToolCallIntent(
        "write-before-plan", "test_change", "{}"
    )
    assert outcome.state.response.status is FleetOpsResponseStatus.ANSWERED


@pytest.mark.asyncio
async def test_read_only_investigation_limit_returns_control_to_model():
    calls = tuple(
        LLMToolCall(
            id=f"read-{index}",
            name="linux_execute_readonly_commands",
            arguments_json="{}",
        )
        for index in range(6)
    )
    llm = FakeLLM(
        [
            *(llm_response(tool_calls=(call,)) for call in calls),
            llm_response(text="converged from the collected evidence"),
        ],
        capabilities=capabilities(),
    )
    tools = FakeToolRuntime(
        [ToolResult.success(f"observation-{index}") for index in range(5)]
    )
    agent = make_agent(llm, tools, tool_registry=registry(ReadOnlyCommandsTool()))
    context, _ = make_context(spec=spec(agent.tool_names), run_id="bounded-read-only")

    outcome = await agent.run(
        FleetOpsRequest(query="investigate then act", environment_id="demo"), context
    )

    assert len(tools.calls) == 5
    assert outcome.state.response.status is FleetOpsResponseStatus.ANSWERED
    assert outcome.state.capability_observations[-1].error.code == (
        "read_only_investigation_limit_reached"
    )
    projected = json.loads(outcome.state.messages[-2].content)
    assert projected["error"]["issues"][0]["correction"].startswith(
        "Use the collected evidence now"
    )
