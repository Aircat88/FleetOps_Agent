from dataclasses import replace
from pathlib import Path

import pytest

from fleetops.application.ports.policy import (
    CapabilityClause,
    CapabilityProtocol,
    EffectClass,
    PlanStage,
    PermissionRequest,
    PolicyDisposition,
    ResourceKind,
    ResourceRef,
)
from fleetops.application.services.permission_service import (
    CapabilityAnalysisError,
    CommandPolicyRule,
    FleetOpsPermissionRequestFactory,
    FleetOpsPolicy,
)
from fleetops.config.policy import load_policy_config
from fleetops.infrastructure.shell.tree_sitter_bash import TreeSitterBashParser
from fleetops.tools.builtin.linux_execute_readonly_commands import (
    ExecuteReadOnlyCommandsInput,
)


def request(*, environment="demo", actor="actor", effect=EffectClass.READ):
    controlled = effect is EffectClass.WRITE
    return PermissionRequest(
        actor_id=actor,
        environment_id=environment,
        protocol=(
            CapabilityProtocol.CONTROLLED_SHELL
            if controlled
            else CapabilityProtocol.SHELL_ARGV
        ),
        resources=(ResourceRef(ResourceKind.HOST, "app-01"),),
        target_ids=("app-01",),
        clauses=(
            CapabilityClause(
                stage=PlanStage.WRITE if controlled else None,
                batch_id="canary" if controlled else None,
                step_id="change" if controlled else None,
                target_id="app-01",
                effect_class=effect,
                normalized_pattern="uname -a",
                path_scope=(),
                timeout_seconds=10,
            ),
        ),
        risk="medium",
        target_count=1,
        concurrency_safe=True,
        tool_name="linux_execute_readonly_commands",
        tool_schema_hash="0" * 64,
        parser_id=None,
        parser_version=None,
        policy_version="fleetops-command-policy-v4",
        executor_version="test-executor-v1",
    )


@pytest.mark.asyncio
async def test_policy_uses_normalized_request_and_denies_before_broad_allow():
    approval_rule = CommandPolicyRule(
        rule_id="test_shell_write_requires_approval",
        disposition=PolicyDisposition.REQUIRE_APPROVAL,
        safe_reason="Exact test Shell write requires approval",
        environments=frozenset({"demo"}),
        protocols=frozenset({CapabilityProtocol.CONTROLLED_SHELL}),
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
@pytest.mark.parametrize(
    ("target_id", "service_id", "command", "expected_rule"),
    (
        (
            "app-02",
            "order-service",
            "sudo -n /usr/local/sbin/fleetops-repair-app-permissions",
            "demo_app_permission_repair_requires_approval",
        ),
        (
            "gateway-01",
            "gateway-service",
            "sudo -n /usr/local/sbin/fleetops-restore-nginx-config",
            "demo_gateway_nginx_requires_approval",
        ),
    ),
)
async def test_demo_recovery_helpers_match_exact_approval_rules(
    target_id, service_id, command, expected_rule
):
    config = load_policy_config(Path("config/policies/demo.yaml"))
    policy = FleetOpsPolicy(
        config.environment_id,
        environment_kind=config.environment_kind,
        version=config.version,
        allowed_actor_ids=config.allowed_actor_ids,
        rules=config.command_rules(),
    )
    base = request(actor="fleetops-console", effect=EffectClass.WRITE)
    clause = replace(
        base.clauses[0],
        target_id=target_id,
        normalized_pattern=command,
        path_scope=("/usr/local/sbin", "/home/fleetops"),
        working_directory="/home/fleetops",
    )
    permission = replace(
        base,
        resources=(ResourceRef(ResourceKind.HOST, target_id),),
        target_ids=(target_id,),
        clauses=(clause,),
        service_ids=(service_id,),
    )

    decision = await policy.evaluate(permission)

    assert decision.disposition is PolicyDisposition.REQUIRE_APPROVAL
    assert decision.matched_rule_ids == (expected_rule,)


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", ("start", "restart"))
async def test_demo_order_service_lifecycle_commands_require_approval(verb):
    config = load_policy_config(Path("config/policies/demo.yaml"))
    policy = FleetOpsPolicy(
        config.environment_id,
        environment_kind=config.environment_kind,
        version=config.version,
        allowed_actor_ids=config.allowed_actor_ids,
        rules=config.command_rules(),
    )
    base = request(actor="fleetops-console", effect=EffectClass.WRITE)
    clause = replace(
        base.clauses[0],
        normalized_pattern=(
            f"/usr/bin/supervisorctl -c /run/fleetops/supervisord.conf {verb} order-service"
        ),
        path_scope=("/run/fleetops", "/home/fleetops"),
        working_directory="/home/fleetops",
    )
    permission = replace(
        base,
        clauses=(clause,),
        actor_id="fleetops-console",
        service_ids=("order-service",),
    )

    decision = await policy.evaluate(permission)

    assert decision.disposition is PolicyDisposition.REQUIRE_APPROVAL
    assert decision.matched_rule_ids == ("demo_order_supervisor_requires_approval",)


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


def _build_readonly_argv(argv: tuple[str, ...]):
    value = ExecuteReadOnlyCommandsInput.model_validate(
        {
            "target_ids": ["app-01"],
            "commands": [
                {
                    "command_id": "inspect",
                    "purpose": "inspect a dynamic path safely",
                    "target_ids": ["app-01"],
                    "argv": list(argv),
                }
            ],
        }
    )
    return FleetOpsPermissionRequestFactory(
        TreeSitterBashParser(),
        policy_version="policy-v1",
    ).build(
        actor_id="actor",
        environment_id="demo",
        protocol=CapabilityProtocol.SHELL_ARGV,
        target_ids=("app-01",),
        validated_input=value,
        read_only=True,
        risk="medium",
        timeout_seconds=10,
        concurrency_safe=True,
        tool_name="linux_execute_readonly_commands",
        tool_schema_hash="0" * 64,
    )


def test_direct_argv_rejects_unexpanded_path_globs():
    with pytest.raises(CapabilityAnalysisError) as caught:
        _build_readonly_argv(
            ("grep", "-rl", "order", "/proc/[0-9]*/cmdline")
        )

    assert caught.value.code == "unexpanded_path_glob"


def test_direct_argv_allows_program_owned_find_patterns():
    permission = _build_readonly_argv(
        ("find", "/proc", "-path", "/proc/[0-9]*/cmdline", "-print")
    )

    assert permission.clauses[0].normalized_pattern


def test_direct_argv_allows_bounded_loopback_http_health_check():
    permission = _build_readonly_argv(
        (
            "/usr/bin/curl",
            "--fail",
            "--silent",
            "--max-time",
            "5",
            "--output",
            "/dev/null",
            "--write-out",
            "%{http_code}",
            "http://127.0.0.1:8080/health",
        )
    )

    assert permission.clauses[0].normalized_pattern


@pytest.mark.parametrize(
    "argv",
    (
        ("curl", "--silent", "https://api.example.com/health"),
        ("curl", "--location", "http://127.0.0.1:8080/health"),
        ("curl", "--output", "result.txt", "http://127.0.0.1:8080/health"),
        ("curl", "--write-out", "%{url_effective}", "http://127.0.0.1:8080/health"),
        ("curl", "--max-time", "31", "http://localhost:8080/health"),
    ),
)
def test_direct_argv_rejects_unsafe_curl_forms(argv):
    with pytest.raises(CapabilityAnalysisError) as caught:
        _build_readonly_argv(argv)

    assert caught.value.code == "command_not_allowed"
