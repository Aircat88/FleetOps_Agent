from pathlib import Path


def test_agent_runtime_does_not_import_product_application_or_provider_modules():
    root = Path("fleetops/agent_runtime")
    source = "\n".join(path.read_text(encoding="utf-8") for path in root.rglob("*.py"))
    forbidden = (
        "fleetops.agents",
        "fleetops.application",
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
