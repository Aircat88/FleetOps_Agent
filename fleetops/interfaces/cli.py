"""Single CLI for live diagnosis, offline fake, and LLM smoke."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from typing import Sequence

from pydantic import BaseModel

from fleetops.agent_runtime.run_context import RunSpec
from fleetops.agent_runtime.tools.invoker import ToolExecutionContext, ToolHandlerOutput
from fleetops.agent_runtime.tools.types import (
    ToolDefinition,
    ToolRegistration,
    ToolRisk,
)
from fleetops.agents.fleetops.agent import (
    AGENT_ID,
    AGENT_VERSION,
    FAKE_AGENT_VERSION,
    FleetOpsAgent,
)
from fleetops.agents.fleetops.prompts import (
    DIAGNOSIS_PROMPT_VERSION,
    FAKE_PROMPT_VERSION,
)
from fleetops.agents.fleetops.schemas import DiagnosisReport, FleetOpsRequest
from fleetops.agents.fleetops.workflow import (
    DIAGNOSIS_WORKFLOW_VERSION,
    FAKE_WORKFLOW_VERSION,
    WORKFLOW_ID,
)
from fleetops.application.ports.policy import PolicyDecision, PolicyDisposition
from fleetops.bootstrap.runtime import (
    build_llm_client,
    build_runtime,
    new_run_context,
)
from fleetops.bootstrap.diagnosis import (
    build_diagnosis_application,
    new_diagnosis_context,
)
from fleetops.config.llm import LLMSettings
from fleetops.config.runtime import RuntimeSettings
from fleetops.llm.types import (
    FinishReason,
    LLMMessage,
    LLMRequest,
    LLMResponse,
    LLMRole,
    TokenUsage,
)
from fleetops.security.redaction import SecretRedactor
from fleetops.testing.fake_event_sink import MemoryEventSink
from fleetops.testing.fake_llm import FakeLLM
from fleetops.testing.fake_ports import (
    MemoryAuditPort,
    MemoryEvidencePort,
    StaticPolicy,
    StaticTargetResolver,
)
from fleetops.testing.fake_tool import ServiceStatusInput, ServiceStatusOutput


async def _service_status_handler(
    request: BaseModel, execution: ToolExecutionContext
) -> ToolHandlerOutput:
    del request, execution
    return ToolHandlerOutput(
        data={"active": False, "exit_code": 1},
        model_text="The service is inactive and its last exit code is 1.",
        raw_output="active=false\nexit_code=1",
    )


def _fake_llm_response() -> LLMResponse:
    return LLMResponse(
        text=json.dumps(
            {
                "hypotheses": [
                    {
                        "cause": "systemd service stopped",
                        "confidence": 0.9,
                        "supporting_evidence_refs": ["ev-1"],
                        "opposing_evidence_refs": [],
                    }
                ],
                "unknowns": ["The reason the service stopped is not yet known."],
                "recommendations": [
                    "Inspect the service journal before proposing remediation."
                ],
            },
            ensure_ascii=False,
        ),
        usage=TokenUsage(input_tokens=20, output_tokens=30, total_tokens=50),
        finish_reason=FinishReason.STOP,
        model="fake-model",
        latency_ms=1,
    )


async def run_fake_diagnosis(
    query: str,
    environment_id: str,
    *,
    actor_id: str = "fake-cli",
) -> DiagnosisReport:
    definition = ToolDefinition(
        name="linux.service_status",
        description="Read a systemd service status from a registered target",
        input_model=ServiceStatusInput,
        output_model=ServiceStatusOutput,
        read_only=True,
        concurrency_safe=True,
        exclusive=False,
        idempotent=True,
        risk=ToolRisk.LOW,
        timeout_seconds=5.0,
    )
    policy = StaticPolicy(
        decision=PolicyDecision(
            disposition=PolicyDisposition.ALLOW,
            reason_code="offline_fake",
            safe_reason="Offline read-only fake is allowed",
        )
    )
    bundle = build_runtime(
        FakeLLM([_fake_llm_response()], model_id="fake-model"),
        RuntimeSettings(),
        (ToolRegistration(definition, _service_status_handler),),
        policy,
        StaticTargetResolver({"app-01", "app-02", "gateway-01", "data-01"}),
        MemoryAuditPort(),
        MemoryEvidencePort(),
        SecretRedactor(),
    )
    spec = RunSpec(
        agent_id=AGENT_ID,
        agent_version=FAKE_AGENT_VERSION,
        workflow_id=WORKFLOW_ID,
        workflow_version=FAKE_WORKFLOW_VERSION,
        environment_id=environment_id,
        model_id=bundle.model_id,
        tool_names=bundle.toolset.names,
        prompt_version=FAKE_PROMPT_VERSION,
        policy_version=bundle.policy_version,
    )
    context = new_run_context(bundle, actor_id, spec, MemoryEventSink())
    outcome = await FleetOpsAgent.create_fake(bundle.runtime).run(
        FleetOpsRequest(query=query, environment_id=environment_id),
        context,
    )
    if outcome.state.report is None:
        raise RuntimeError(outcome.error_message or "Diagnosis did not produce a report")
    return outcome.state.report


async def _run_live_smoke(prompt: str) -> str:
    settings = LLMSettings()
    llm = build_llm_client(settings)
    response = await llm.generate(
        LLMRequest(
            messages=(LLMMessage(role=LLMRole.USER, content=prompt),),
            temperature=0.0,
            max_output_tokens=128,
        )
    )
    return response.text or ""


async def run_diagnosis(
    query: str,
    environment_id: str,
    *,
    actor_id: str = "diagnosis-cli",
) -> DiagnosisReport:
    llm_settings = LLMSettings()
    llm = build_llm_client(llm_settings)
    application = build_diagnosis_application(
        llm,
        redaction_secrets=(llm_settings.api_key.get_secret_value(),),
    )
    spec = RunSpec(
        agent_id=AGENT_ID,
        agent_version=AGENT_VERSION,
        workflow_id=WORKFLOW_ID,
        workflow_version=DIAGNOSIS_WORKFLOW_VERSION,
        environment_id=environment_id,
        model_id=application.runtime.model_id,
        tool_names=application.runtime.toolset.names,
        prompt_version=DIAGNOSIS_PROMPT_VERSION,
        policy_version=application.runtime.policy_version,
    )
    context = new_diagnosis_context(application, actor_id=actor_id, spec=spec)
    try:
        outcome = await application.agent.run(
            FleetOpsRequest(query=query, environment_id=environment_id), context
        )
    finally:
        await application.close()
    if outcome.state.report is None:
        raise RuntimeError(outcome.error_message or "Diagnosis did not produce a report")
    return outcome.state.report


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fleetops")
    subparsers = parser.add_subparsers(dest="command", required=True)
    diagnose = subparsers.add_parser("diagnose", help="run the live read-only diagnosis")
    diagnose.add_argument("query")
    diagnose.add_argument("--environment", default="demo")
    fake = subparsers.add_parser("diagnose-fake", help="run the offline fake slice")
    fake.add_argument("query")
    fake.add_argument("--environment", default="demo")
    smoke = subparsers.add_parser(
        "llm-smoke", help="explicitly call the configured LLM endpoint"
    )
    smoke.add_argument("--prompt", default="Reply with: FleetOps LLM smoke OK")
    return parser


async def _async_main(args: argparse.Namespace) -> int:
    try:
        if args.command == "diagnose":
            report = await run_diagnosis(args.query, args.environment)
            print(report.model_dump_json(indent=2))
            return 0
        if args.command == "diagnose-fake":
            report = await run_fake_diagnosis(args.query, args.environment)
            print(report.model_dump_json(indent=2))
            return 0
        if args.command == "llm-smoke":
            print(await _run_live_smoke(args.prompt))
            return 0
    except asyncio.CancelledError:
        print("FleetOps run cancelled", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"FleetOps command failed: {exc}", file=sys.stderr)
        return 1
    return 2


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    return asyncio.run(_async_main(args))


if __name__ == "__main__":
    raise SystemExit(main())
