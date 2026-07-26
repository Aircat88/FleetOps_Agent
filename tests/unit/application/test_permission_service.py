import pytest

from fleetops.application.ports.policy import (
    CapabilityProtocol,
    EffectClass,
    PermissionRequest,
    PolicyDisposition,
    ResourceKind,
    ResourceRef,
)
from fleetops.application.services.permission_service import CommandPolicyRule, FleetOpsPolicy


def request(*, environment="demo", actor="actor", effect=EffectClass.READ):
    return PermissionRequest(
        actor_id=actor,
        environment_id=environment,
        protocol=CapabilityProtocol.SHELL_ARGV,
        resources=(ResourceRef(ResourceKind.HOST, "app-01"),),
        target_ids=("app-01",),
        normalized_patterns=("uname -a",),
        parsed_commands=(),
        working_directory=None,
        path_scope=(),
        network_scope=(),
        effect_class=effect,
        risk="medium",
        timeout_seconds=10,
        target_count=1,
        concurrency_safe=True,
        tool_name="linux_execute_readonly_commands",
        tool_schema_hash="0" * 64,
        parser_id=None,
        parser_version=None,
        policy_version="fleetops-command-policy-v2",
        executor_version="test-executor-v1",
    )


@pytest.mark.asyncio
async def test_policy_uses_normalized_request_and_denies_before_broad_allow():
    approval_rule = CommandPolicyRule(
        rule_id="test_shell_write_requires_approval",
        disposition=PolicyDisposition.REQUIRE_APPROVAL,
        safe_reason="Exact test Shell write requires approval",
        environments=frozenset({"demo"}),
        protocols=frozenset({CapabilityProtocol.SHELL_ARGV}),
        target_ids=frozenset({"app-01"}),
        command_patterns=("uname *",),
        effects=frozenset({EffectClass.WRITE}),
        max_target_count=1,
        max_timeout_seconds=10,
    )
    policy = FleetOpsPolicy("demo", rules=(approval_rule,))

    allowed = await policy.evaluate(request())
    wrong_environment = await policy.evaluate(request(environment="other"))
    production_write = await FleetOpsPolicy("prod", rules=(approval_rule,)).evaluate(
        request(environment="prod", effect=EffectClass.WRITE)
    )
    proposed_write = await policy.evaluate(request(effect=EffectClass.WRITE))

    assert allowed.disposition is PolicyDisposition.ALLOW
    assert wrong_environment.disposition is PolicyDisposition.DENY
    assert production_write.disposition is PolicyDisposition.DENY
    assert production_write.reason_code == "production_write_denied"
    assert proposed_write.disposition is PolicyDisposition.REQUIRE_APPROVAL


@pytest.mark.asyncio
async def test_actor_rule_is_fail_closed():
    policy = FleetOpsPolicy("demo", allowed_actor_ids=frozenset({"operator"}))
    decision = await policy.evaluate(request(actor="unknown"))
    assert decision.disposition is PolicyDisposition.DENY
    assert decision.reason_code == "actor_denied"


@pytest.mark.asyncio
async def test_declarative_deny_wins_over_matching_approval_rule():
    approval = CommandPolicyRule(
        "approval",
        PolicyDisposition.REQUIRE_APPROVAL,
        "approval",
        environments=frozenset({"demo"}),
        effects=frozenset({EffectClass.WRITE}),
    )
    deny = CommandPolicyRule(
        "deny",
        PolicyDisposition.DENY,
        "deny",
        environments=frozenset({"demo"}),
        effects=frozenset({EffectClass.WRITE}),
    )
    decision = await FleetOpsPolicy("demo", rules=(approval, deny)).evaluate(
        request(effect=EffectClass.WRITE)
    )
    assert decision.disposition is PolicyDisposition.DENY
    assert decision.reason_code == "deny"
