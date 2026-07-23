import pytest
from pydantic import BaseModel

from fleetops.agent_runtime.tools.types import ToolDefinition, ToolRisk
from fleetops.application.ports.policy import PolicyDisposition
from fleetops.application.services.read_only_policy import Phase1ReadOnlyPolicy


class Input(BaseModel):
    target_ids: tuple[str, ...]


class Output(BaseModel):
    ok: bool


def tool(read_only=True):
    return ToolDefinition(
        name="linux.test",
        description="test",
        input_model=Input,
        output_model=Output,
        read_only=read_only,
        concurrency_safe=read_only,
        exclusive=not read_only,
        idempotent=True,
        risk=ToolRisk.LOW,
        timeout_seconds=1,
    )


@pytest.mark.asyncio
async def test_phase1_policy_allows_only_read_only_tools_in_its_environment():
    policy = Phase1ReadOnlyPolicy("demo")
    allowed = await policy.evaluate(
        "actor", "demo", tool(), ("app-01",), Input(target_ids=("app-01",))
    )
    denied = await policy.evaluate(
        "actor", "prod", tool(), ("app-01",), Input(target_ids=("app-01",))
    )
    write = await policy.evaluate(
        "actor", "demo", tool(False), ("app-01",), Input(target_ids=("app-01",))
    )
    assert allowed.disposition is PolicyDisposition.ALLOW
    assert denied.disposition is PolicyDisposition.DENY
    assert write.disposition is PolicyDisposition.DENY
