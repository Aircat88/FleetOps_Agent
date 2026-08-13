from pathlib import Path
import subprocess
import sys
import tomllib


def test_operator_console_is_the_only_cli_entry_point():
    with Path("pyproject.toml").open("rb") as stream:
        scripts = tomllib.load(stream)["project"]["scripts"]
    assert scripts == {"fleetops-console": "fleetops.console.cli:main"}
    assert tuple(Path("fleetops").rglob("cli.py")) == (
        Path("fleetops/console/cli.py"),
    )


def test_agent_runtime_does_not_import_product_application_or_provider_modules():
    root = Path("fleetops/agent_runtime")
    source = "\n".join(path.read_text(encoding="utf-8") for path in root.rglob("*.py"))
    forbidden = (
        "fleetops.agents",
        "fleetops.application",
        "fleetops.infrastructure",
        "fleetops.tools",
        "import openai",
        "from openai",
        "asyncssh",
        "paramiko",
    )
    for value in forbidden:
        assert value not in source


def test_phase_zero_has_no_deferred_framework_modules():
    product_source = "\n".join(
        path.read_text(encoding="utf-8") for path in Path("fleetops").rglob("*.py")
    )
    forbidden_class_names = (
        "class BaseAgent",
        "class ChatAgent",
        "class ReActAgent",
        "class ReflectionAgent",
        "class PlanAndSolve",
        "class CapabilityPlugin",
    )
    for value in forbidden_class_names:
        assert value not in product_source


def test_application_does_not_import_product_agents_or_infrastructure():
    root = Path("fleetops/application")
    source = "\n".join(path.read_text(encoding="utf-8") for path in root.rglob("*.py"))
    for value in ("fleetops.agents", "fleetops.infrastructure", "asyncssh"):
        assert value not in source


def test_session_boundaries_keep_runtime_agent_and_cli_responsibilities_separate():
    runtime_source = "\n".join(
        path.read_text(encoding="utf-8")
        for path in Path("fleetops/agent_runtime").rglob("*.py")
    )
    service_source = Path(
        "fleetops/agents/fleetops/session_service.py"
    ).read_text(encoding="utf-8")
    cli_source = "\n".join(
        path.read_text(encoding="utf-8")
        for path in Path("fleetops/console").rglob("*.py")
    )

    assert "SessionService" not in runtime_source
    assert "asyncssh" not in service_source
    assert "ToolHandler" not in service_source
    assert "FleetOpsAgentState" not in cli_source

    from fleetops.agents.fleetops.agent import FleetOpsAgent

    assert {field.name for field in FleetOpsAgent.__dataclass_fields__.values()} == {
        "runtime",
        "tools",
        "loop",
        "tool_names",
        "run_audit",
        "session_store",
    }


def test_tool_runtime_nodes_and_workflow_never_route_by_concrete_tool_name():
    paths = (
        Path("fleetops/tools/core/runtime.py"),
        Path("fleetops/agents/fleetops/agent_loop.py"),
        Path("fleetops/agents/fleetops/workflow.py"),
    )
    assert not Path("fleetops/agents/fleetops/nodes.py").exists()
    source = "\n".join(path.read_text(encoding="utf-8") for path in paths)
    for name in (
        "fleetops_request_user_input",
        "fleetops_get_environment_context",
        "linux_execute_readonly_commands",
        "linux_execute_controlled_commands",
        "calculator_calculate_expression",
        "local_execute_command",
    ):
        assert name not in source


def test_concrete_tools_do_not_import_each_other_and_have_one_factory_each():
    builtin = Path("fleetops/tools/builtin")
    modules = tuple(
        path for path in builtin.glob("*.py") if path.name != "__init__.py"
    )
    assert modules
    for path in modules:
        source = path.read_text(encoding="utf-8")
        assert "fleetops.tools.builtin." not in source
        assert source.count("def create_tool(") == 1


def test_local_tool_depends_on_application_port_not_infrastructure_adapter():
    source = Path("fleetops/tools/builtin/local_execute_command.py").read_text(
        encoding="utf-8"
    )
    dependencies = Path("fleetops/tools/core/dependencies.py").read_text(
        encoding="utf-8"
    )
    assert "fleetops.application.ports.local_execution" in source
    assert "fleetops.infrastructure.local" not in source + dependencies


def test_phase62_rejects_scenario_tools_and_domain_routing():
    production = "\n".join(
        path.read_text(encoding="utf-8") for path in Path("fleetops").rglob("*.py")
    )
    prompt = Path("fleetops/agents/fleetops/prompts.py").read_text(encoding="utf-8")

    for legacy_name in (
        "local_system_inspect",
        "local_system_inspection",
        "inspect_python_environments",
    ):
        assert legacy_name not in production
    assert "没有专用能力时才考虑通用执行能力" not in prompt
    assert "<capability_generalization>" in prompt


def test_default_tools_declare_governed_capability_metadata():
    from fleetops.config.agent_tools import load_agent_tool_config

    configured = load_agent_tool_config(Path("config/agents/fleetops.yaml"))
    assert "local_system_inspect" not in configured.tools
    local_source = Path("fleetops/tools/builtin/local_execute_command.py").read_text(
        encoding="utf-8"
    )
    assert "ToolEffectMode.DYNAMIC" in local_source
    assert "ToolEffectKind.DYNAMIC" in local_source
    assert "authority_owner=" in local_source


def test_default_tool_governance_manifest_and_review_gate_stay_in_sync():
    from fleetops.config.agent_tools import load_agent_tool_config

    configured = load_agent_tool_config(Path("config/agents/fleetops.yaml"))
    manifest = Path("design_guidelines/tool_governance/README.md").read_text(
        encoding="utf-8"
    )
    template = Path(".github/pull_request_template.md").read_text(encoding="utf-8")
    adr_template = Path(
        "design_guidelines/tool_governance/TOOL_ADR_TEMPLATE.md"
    ).read_text(encoding="utf-8")

    for tool_name in configured.tools:
        assert f"`{tool_name}`" in manifest
    for required in (
        "Capability boundary",
        "Protocol",
        "Authority owner",
        "Effect owner / mode",
        "反事实替换测试",
        "删除或合并触发条件",
    ):
        assert required in adr_template
    assert "名词替换反事实测试" in template
    assert "design_guidelines/tool_governance/README.md" in template


def test_calculator_has_independent_retention_decision_and_evidence():
    decision = Path(
        "design_guidelines/tool_governance/adr/ADR-0001-calculator-retention.md"
    ).read_text(encoding="utf-8")

    assert "不能仅因参考项目没有 Calculator 就删除" in decision
    assert "tests/e2e/test_tool_plugin_loop.py" in decision
    assert "真实模型回归" in decision


def test_application_permission_service_imports_in_fresh_process():
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from fleetops.application.services.permission_service "
                "import FleetOpsPolicy; print(FleetOpsPolicy.__name__)"
            ),
        ],
        cwd=Path.cwd(),
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "FleetOpsPolicy"


def test_permission_implementation_owners_are_split_and_facade_is_compatibility_only():
    facade = Path(
        "fleetops/application/services/permission_service.py"
    ).read_text(encoding="utf-8")
    production = "\n".join(
        path.read_text(encoding="utf-8")
        for path in Path("fleetops").rglob("*.py")
        if path.name != "permission_service.py"
    )

    assert "class FleetOpsPermissionRequestFactory" not in facade
    assert "class FleetOpsPolicy" not in facade
    assert "services.permission_service import" not in production
