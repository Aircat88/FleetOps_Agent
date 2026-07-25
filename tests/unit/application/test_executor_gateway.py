from __future__ import annotations

import asyncio
import json

import pytest
from pydantic import BaseModel

from fleetops.agent_runtime.tools.catalog import ToolCatalog
from fleetops.agent_runtime.tools.invoker import ToolHandlerOutput, TransportError
from fleetops.agent_runtime.tools.types import (
    TargetResult,
    ToolCallIntent,
    ToolDefinition,
    ToolErrorCategory,
    ToolErrorInfo,
    ToolExecutionRequest,
    ToolRisk,
    ToolStatus,
)
from fleetops.application.ports.audit import AuditEvent
from fleetops.application.ports.policy import PolicyDecision, PolicyDisposition
from fleetops.application.services.tool_executor import (
    ToolExecutionStatus,
    ToolExecutor,
)
from fleetops.application.services.tool_gateway import ToolGateway
from fleetops.testing.fake_ports import (
    FakeRedactor,
    MemoryAuditPort,
    MemoryEvidencePort,
    StaticPolicy,
    StaticTargetResolver,
)
from tests.conftest import make_context, make_spec


class Input(BaseModel):
    target_id: str
    service_name: str


class Output(BaseModel):
    active: bool
    message: str
    nested: dict[str, str] = {}


def definition(**overrides):
    values = dict(
        name="linux_service_status",
        description="status",
        input_model=Input,
        output_model=Output,
        read_only=True,
        concurrency_safe=True,
        exclusive=False,
        idempotent=True,
        risk=ToolRisk.LOW,
        timeout_seconds=0.2,
        max_attempts=1,
    )
    values.update(overrides)
    return ToolDefinition(**values)


def intent(arguments=None, *, name="linux_service_status"):
    return ToolCallIntent(
        "call-1",
        name,
        json.dumps(
            arguments
            if arguments is not None
            else {"target_id": "app-01", "service_name": "order-service"}
        ),
    )


class Handler:
    def __init__(self, output=None, error=None):
        self.output = output or ToolHandlerOutput(
            data={"active": False, "message": "inactive", "nested": {}},
            model_text="inactive",
            raw_output="inactive",
        )
        self.error = error
        self.calls = 0

    async def __call__(self, request, execution):
        del request, execution
        self.calls += 1
        if self.error:
            raise self.error
        return self.output


def gateway_setup(
    *,
    tool=None,
    handler=None,
    policy=None,
    targets=None,
    audit=None,
    evidence=None,
    redactor=None,
):
    tool = tool or definition()
    handler = handler or Handler()
    catalog = ToolCatalog((tool,))
    executor = ToolExecutor({tool.name: handler}, 2)
    audit = audit or MemoryAuditPort()
    evidence = evidence or MemoryEvidencePort()
    gateway = ToolGateway(
        catalog,
        executor,
        policy or StaticPolicy(),
        targets or StaticTargetResolver({"app-01"}),
        audit,
        evidence,
        redactor or FakeRedactor(),
    )
    spec = make_spec(tool_names=(tool.name,))
    context, sink = make_context(spec=spec)
    return gateway, handler, audit, evidence, context, sink


@pytest.mark.asyncio
async def test_invisible_tool_never_reaches_handler():
    gateway, handler, _, _, context, _ = gateway_setup()
    context.spec = make_spec(tool_names=())
    result = await gateway.invoke(intent(), context)
    assert result.status is ToolStatus.DENIED
    assert result.error.code == "tool_not_visible"
    assert handler.calls == 0


@pytest.mark.parametrize("arguments_json", ["[]", "not-json"])
@pytest.mark.asyncio
async def test_non_object_or_invalid_json_fails_before_handler(arguments_json):
    gateway, handler, _, _, context, _ = gateway_setup()
    result = await gateway.invoke(
        ToolCallIntent("call-1", "linux_service_status", arguments_json), context
    )
    assert result.status is ToolStatus.FAILED
    assert result.error.category is ToolErrorCategory.VALIDATION
    assert handler.calls == 0


@pytest.mark.asyncio
async def test_pydantic_validation_fails_before_handler():
    gateway, handler, _, _, context, _ = gateway_setup()
    result = await gateway.invoke(intent({"target_id": "app-01"}), context)
    assert result.error.code == "invalid_arguments"
    assert handler.calls == 0


@pytest.mark.asyncio
async def test_unknown_target_is_denied_before_policy_and_handler():
    gateway, handler, _, _, context, _ = gateway_setup()
    result = await gateway.invoke(
        intent({"target_id": "unknown", "service_name": "order-service"}), context
    )
    assert result.status is ToolStatus.DENIED
    assert result.error.code == "target_not_allowed"
    assert handler.calls == 0


@pytest.mark.asyncio
async def test_policy_denial_is_audited_and_does_not_execute():
    policy = StaticPolicy(
        PolicyDecision(
            disposition=PolicyDisposition.DENY,
            reason_code="environment_denied",
            safe_reason="Environment is read-only",
        )
    )
    gateway, handler, audit, _, context, _ = gateway_setup(policy=policy)
    result = await gateway.invoke(intent(), context)
    assert result.status is ToolStatus.DENIED
    assert handler.calls == 0
    assert [record.event for record in audit.records] == [
        AuditEvent.PROPOSED,
        AuditEvent.DENIED,
    ]


@pytest.mark.asyncio
async def test_audit_started_must_succeed_before_handler_runs():
    audit = MemoryAuditPort(fail_on_event="started")
    gateway, handler, _, _, context, _ = gateway_setup(audit=audit)
    result = await gateway.invoke(intent(), context)
    assert result.status is ToolStatus.FAILED
    assert result.error.code == "audit_started_failed"
    assert handler.calls == 0


@pytest.mark.asyncio
async def test_audit_proposed_failure_fails_closed_before_policy_and_handler():
    audit = MemoryAuditPort(fail_on_event="proposed")
    gateway, handler, _, _, context, _ = gateway_setup(audit=audit)
    result = await gateway.invoke(intent(), context)
    assert result.status is ToolStatus.FAILED
    assert result.error.code == "audit_proposed_failed"
    assert handler.calls == 0


@pytest.mark.asyncio
async def test_policy_exception_fails_closed_and_is_audited():
    class BrokenPolicy:
        version = "test-policy-v1"

        async def evaluate(self, *args):
            raise RuntimeError("policy internals")

    gateway, handler, audit, _, context, _ = gateway_setup(policy=BrokenPolicy())
    result = await gateway.invoke(intent(), context)
    assert result.status is ToolStatus.FAILED
    assert result.error.code == "policy_evaluation_failed"
    assert handler.calls == 0
    assert audit.records[-1].event is AuditEvent.FAILED


@pytest.mark.asyncio
async def test_success_recursively_redacts_evidence_result_and_targets():
    secret = "TOP-SECRET"
    target = TargetResult(
        "app-01",
        ToolStatus.SUCCESS,
        data={"detail": f"nested {secret}"},
    )
    output = ToolHandlerOutput(
        data={
            "active": False,
            "message": f"message {secret}",
            "nested": {"value": secret},
        },
        model_text=f"summary {secret}",
        raw_output=f"raw {secret}",
        target_results=(target,),
    )
    gateway, handler, audit, evidence, context, sink = gateway_setup(
        handler=Handler(output), redactor=FakeRedactor((secret,))
    )
    result = await gateway.invoke(intent(), context)
    assert result.status is ToolStatus.SUCCESS
    assert result.evidence_refs == ("ev-1",)
    combined = json.dumps(
        {
            "summary": result.summary,
            "data": result.data,
            "targets": [item.data for item in result.target_results],
            "evidence": evidence.entries[0],
            "events": [event.to_dict() for event in sink.events],
        },
        default=str,
    )
    assert secret not in combined
    assert handler.calls == 1
    assert [record.event for record in audit.records] == [
        AuditEvent.PROPOSED,
        AuditEvent.STARTED,
        AuditEvent.COMPLETED,
    ]


@pytest.mark.asyncio
async def test_evidence_failure_downgrades_read_only_result_to_partial():
    gateway, _, _, _, context, _ = gateway_setup(evidence=MemoryEvidencePort(fail=True))
    result = await gateway.invoke(intent(), context)
    assert result.status is ToolStatus.PARTIAL
    assert result.error.code == "evidence_save_failed"


@pytest.mark.asyncio
async def test_outcome_audit_failure_downgrades_success_to_partial():
    audit = MemoryAuditPort(fail_on_event="completed")
    gateway, _, _, _, context, _ = gateway_setup(audit=audit)
    result = await gateway.invoke(intent(), context)
    assert result.status is ToolStatus.PARTIAL
    assert result.error.code == "audit_outcome_failed"


@pytest.mark.asyncio
async def test_write_tool_is_hard_denied_in_phase_zero_even_if_policy_allows():
    write_tool = definition(
        read_only=False,
        concurrency_safe=False,
        exclusive=True,
        idempotent=False,
    )
    gateway, handler, audit, _, context, _ = gateway_setup(tool=write_tool)
    result = await gateway.invoke(intent(), context)
    assert result.status is ToolStatus.DENIED
    assert result.error.code == "approval_required"
    assert handler.calls == 0
    assert audit.records[-1].event is AuditEvent.DENIED


@pytest.mark.asyncio
async def test_executor_retries_only_retryable_transport_for_read_only_idempotent_tool():
    calls = 0

    async def flaky(request, execution):
        nonlocal calls
        del request, execution
        calls += 1
        if calls == 1:
            raise TransportError("temporary transport failure")
        return ToolHandlerOutput(
            data={"active": True, "message": "ok", "nested": {}},
            model_text="ok",
        )

    tool = definition(max_attempts=2)
    executor = ToolExecutor(
        {tool.name: flaky}, 1, sleep=lambda delay: asyncio.sleep(0)
    )
    context, _ = make_context(spec=make_spec(tool_names=(tool.name,)))
    request = ToolExecutionRequest(
        intent(), tool, Input(target_id="app-01", service_name="order-service"), ("app-01",)
    )
    outcome = await executor.execute(request, context)
    assert outcome.status is ToolExecutionStatus.SUCCESS
    assert outcome.timing.attempts == 2
    assert calls == 2


@pytest.mark.asyncio
async def test_executor_timeout_and_output_validation_are_stable_failures():
    async def blocked(request, execution):
        del request, execution
        await asyncio.Event().wait()

    timeout_tool = definition(timeout_seconds=0.001)
    context, _ = make_context(spec=make_spec(tool_names=(timeout_tool.name,)))
    request = ToolExecutionRequest(
        intent(), timeout_tool, Input(target_id="app-01", service_name="x"), ("app-01",)
    )
    timeout_outcome = await ToolExecutor({timeout_tool.name: blocked}, 1).execute(
        request, context
    )
    assert timeout_outcome.error.category is ToolErrorCategory.TIMEOUT

    bad_handler = Handler(
        ToolHandlerOutput(data={"active": "not-bool"}, model_text="bad")
    )
    invalid_outcome = await ToolExecutor({timeout_tool.name: bad_handler}, 1).execute(
        request, context
    )
    assert invalid_outcome.error.code == "output_validation_failed"


@pytest.mark.asyncio
async def test_executor_preserves_partial_target_results():
    failed = TargetResult(
        "app-02",
        ToolStatus.FAILED,
        error=ToolErrorInfo(
            "remote_failed",
            ToolErrorCategory.REMOTE_EXECUTION,
            "remote failed",
            False,
        ),
    )
    output = ToolHandlerOutput(
        data={"active": False, "message": "mixed", "nested": {}},
        model_text="mixed",
        target_results=(
            TargetResult("app-01", ToolStatus.SUCCESS, data={"active": False}),
            failed,
        ),
    )
    tool = definition()
    context, _ = make_context(spec=make_spec(tool_names=(tool.name,)))
    request = ToolExecutionRequest(
        intent(), tool, Input(target_id="app-01", service_name="x"), ("app-01", "app-02")
    )
    outcome = await ToolExecutor({tool.name: Handler(output)}, 1).execute(request, context)
    assert outcome.status is ToolExecutionStatus.PARTIAL
    assert outcome.output.target_results == output.target_results


@pytest.mark.asyncio
async def test_handler_cannot_return_governance_denied_status():
    denied = TargetResult(
        "app-01",
        ToolStatus.DENIED,
        error=ToolErrorInfo(
            "fake_denial", ToolErrorCategory.PERMISSION, "not handler-owned", False
        ),
    )
    output = ToolHandlerOutput(
        data={"active": False, "message": "bad", "nested": {}},
        model_text="bad",
        target_results=(denied,),
    )
    tool = definition()
    context, _ = make_context(spec=make_spec(tool_names=(tool.name,)))
    request = ToolExecutionRequest(
        intent(), tool, Input(target_id="app-01", service_name="x"), ("app-01",)
    )
    outcome = await ToolExecutor({tool.name: Handler(output)}, 1).execute(request, context)
    assert outcome.status is ToolExecutionStatus.FAILED
    assert outcome.error.code == "handler_returned_denied"
