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
from fleetops.tools.builtin.local_execute_command import LocalExecuteCommandTool
from fleetops.tools.core.types import ToolEffectKind, ToolEffectMode
from fleetops.application.services.deny_patterns import DenyPatternMatcher
from fleetops.infrastructure.workspace.local_workspace import LocalWorkspace
from fleetops.infrastructure.session.sqlite import SQLiteSessionStore
from fleetops.application.services.skill_service import SkillService
from fleetops.application.services.verification_catalog import VerificationCatalog
from fleetops.infrastructure.search.brave_adapter import DisabledSearchAdapter
from fleetops.infrastructure.lsp.manager import LspManager
from fleetops.config.lsp import LspSettings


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
        web=object(),  # type: ignore[arg-type]
        search=DisabledSearchAdapter(),
        verification_catalog=VerificationCatalog(),
        lsp=LspManager(LspSettings(enabled=False)),
        task_records=object(),
        skills=SkillService(SQLiteSessionStore(workspace_root / "sessions.sqlite3"), root=workspace_root / "skills"),
    )


def test_real_allowlist_loads_all_frozen_phase10_tools(tmp_path):
    config = load_agent_tool_config(Path("config/agents/fleetops.yaml"))
    registry = ToolLoader().load(config.tools, dependencies(tmp_path))

    assert registry.frozen is True
    assert set(config.tools) == {
        "fleetops_request_user_input",
        "update_task_record",
        "linux_execute_readonly_commands",
        "calculator_calculate_expression",
        "local_execute_command",
        "local_execute_readonly_commands",
        "run_verification",
        "lsp_query",
        "read_file",
        "read_skill",
        "list_files",
        "search_text",
        "create_file",
        "edit_file",
        "apply_patch",
        "web_fetch",
        "web_search",
    }
    assert registry.snapshot().names == tuple(sorted(config.tools))
    assert {item.name for item in registry.get_llm_specs(registry.snapshot().names)} == set(config.tools)
    for name in config.tools:
        registration = registry.resolve(name)
        assert registration is not None
        assert registration.definition.name == registration.tool.name == name
        assert registration.definition.input_model.model_json_schema()["type"] == "object"
        assert registration.definition.operation_family
        assert registration.definition.authority_owner
        assert registration.definition.effect_mode in set(ToolEffectMode)

    assert registry.resolve("fleetops_present_plan") is None
    task_record = registry.resolve("update_task_record")
    assert task_record is not None
    assert set(task_record.definition.input_model.model_fields) == {"goal", "steps"}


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


def test_local_execute_declares_dynamic_effect_contract():
    definition = LocalExecuteCommandTool(object()).get_definition()  # type: ignore[arg-type]

    assert definition.effect_mode is ToolEffectMode.DYNAMIC
    assert definition.effect_kind is ToolEffectKind.DYNAMIC
    assert definition.protocol.value == "local_shell"
    assert definition.operation_family == "local.shell"
    assert definition.authority_owner == "local_execution_runtime"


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
