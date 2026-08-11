from dataclasses import replace
from pathlib import Path

import pytest
from pydantic import ValidationError

from fleetops.application.services.inventory_service import InventoryService
from fleetops.application.services.controlled_execution_service import ControlledExecutionService
from fleetops.testing.fake_ports import MemoryAuditPort
from fleetops.testing.fake_ports import MemoryArtifactStore
from fleetops.config.agent_tools import AgentToolConfig, load_agent_tool_config
from fleetops.infrastructure.inventory.yaml_repository import YamlInventoryRepository
from fleetops.tools.core.dependencies import ToolDependencies
from fleetops.tools.core.loader import ToolLoadError, ToolLoader
from fleetops.tools.core.registry import DuplicateToolError, ToolRegistry
from fleetops.tools.builtin.fleetops_request_user_input import RequestUserInputTool
from fleetops.application.services.deny_patterns import DenyPatternMatcher
from fleetops.infrastructure.workspace.local_workspace import LocalWorkspace


def dependencies(workspace_root: Path) -> ToolDependencies:
    inventory = InventoryService(
        YamlInventoryRepository(Path("infra/demo/inventory/demo.yaml")).load()
    )
    return ToolDependencies(
        inventory=inventory,
        remote_access=object(),  # type: ignore[arg-type]
        controlled_execution=ControlledExecutionService(
            object(), MemoryAuditPort(), "/home/fleetops"  # type: ignore[arg-type]
        ),
        local_execution=object(),  # type: ignore[arg-type]
        local_deny_matcher=DenyPatternMatcher.empty(),
        workspace=LocalWorkspace(workspace_root),
        artifacts=MemoryArtifactStore(),
        task_plans=object(),  # type: ignore[arg-type]
        web=object(),  # type: ignore[arg-type]
    )


def test_real_allowlist_loads_all_frozen_phase5_tools(tmp_path):
    config = load_agent_tool_config(Path("config/agents/fleetops.yaml"))
    registry = ToolLoader().load(config.tools, dependencies(tmp_path))

    assert registry.frozen is True
    assert set(config.tools) == {
        "fleetops_request_user_input",
        "fleetops_get_environment_context",
        "linux_execute_readonly_commands",
        "linux_execute_controlled_commands",
        "calculator_calculate_expression",
        "local_execute_command",
        "fleetops_present_plan",
        "read_file",
        "list_files",
        "search_text",
        "create_file",
        "edit_file",
        "apply_patch",
        "sftp_upload",
        "sftp_download",
        "web_fetch",
    }
    assert registry.snapshot().names == tuple(sorted(config.tools))
    assert {item.name for item in registry.get_llm_specs(registry.snapshot().names)} == set(config.tools)
    for name in config.tools:
        registration = registry.resolve(name)
        assert registration is not None
        assert registration.definition.name == registration.tool.name == name
        assert registration.definition.input_model.model_json_schema()["type"] == "object"

    present_plan_schema = registry.resolve(
        "fleetops_present_plan"
    ).definition.input_model.model_json_schema()
    assert "workspace_root" not in present_plan_schema["properties"]
    assert "machine_scope" not in present_plan_schema["properties"]


def test_registry_rejects_duplicate_and_mutation_after_freeze():
    registry = ToolRegistry()
    registry.register(RequestUserInputTool())
    with pytest.raises(DuplicateToolError):
        registry.register(RequestUserInputTool())
    registry.freeze()
    with pytest.raises(RuntimeError):
        registry.register(RequestUserInputTool())


def test_tool_behavior_metadata_rejects_untyped_values():
    definition = RequestUserInputTool().get_definition()
    with pytest.raises(TypeError, match="progress_kind"):
        replace(definition, progress_kind="user_inpt")


@pytest.mark.parametrize(
    "payload",
    [
        {"schema_version": 2, "agent_id": "fleetops", "tools": ["valid_tool"]},
        {"schema_version": 1, "agent_id": "other", "tools": ["valid_tool"]},
        {"schema_version": 1, "agent_id": "fleetops", "tools": ["valid_tool", "valid_tool"]},
        {"schema_version": 1, "agent_id": "fleetops", "tools": ["Invalid.Tool"]},
    ],
)
def test_agent_tool_config_fails_closed(payload):
    with pytest.raises(ValidationError):
        AgentToolConfig.model_validate(payload)


def test_loader_does_not_scan_or_load_unknown_names(tmp_path):
    with pytest.raises(ToolLoadError):
        ToolLoader().load(("unknown_tool",), dependencies(tmp_path))
