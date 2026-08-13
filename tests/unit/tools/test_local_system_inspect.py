from pathlib import Path
import shutil
import sys

import pytest

from fleetops.application.ports.local_system_inspection import (
    LocalSystemInspectionResult,
    PythonEnvironmentInfo,
)
from fleetops.infrastructure.local.system_inspector import LocalSystemInspector
from fleetops.tools.builtin.local_system_inspect import (
    LocalSystemInspectInput,
    LocalSystemInspectTool,
)
from fleetops.tools.core.types import ToolEffectKind, ToolExecutionContext


@pytest.mark.asyncio
async def test_inspector_reports_current_interpreter_without_writes():
    result = await LocalSystemInspector().inspect_python_environments(
        workspace_root=None,
        include_workspace=False,
        include_conda=False,
        timeout_seconds=10,
    )

    assert result.environments
    assert sum(item.is_active for item in result.environments) == 1
    assert all(item.interpreter_path for item in result.environments)
    assert "current_process" in result.discovery_methods


@pytest.mark.asyncio
async def test_workspace_probe_checks_only_named_virtual_environment(tmp_path):
    root = tmp_path / ".venv" / "Scripts"
    root.mkdir(parents=True)
    executable = root / "python.exe"
    shutil.copy2(sys.executable, executable)

    result = await LocalSystemInspector().inspect_python_environments(
        workspace_root=tmp_path,
        include_workspace=True,
        include_conda=False,
        timeout_seconds=1,
    )

    candidate = next(
        item for item in result.environments
        if Path(item.interpreter_path) == executable.resolve()
    )
    assert candidate.environment_kind == "workspace"
    assert candidate.environment_root == str((tmp_path / ".venv").resolve())
    assert candidate.confidence == "candidate"
    assert result.incomplete is True


class StaticInspector:
    async def inspect_python_environments(self, **_kwargs):
        return LocalSystemInspectionResult(
            platform="windows",
            environments=(PythonEnvironmentInfo(
                interpreter_path="C:/Python/python.exe",
                version="3.13.5",
                implementation="cpython",
                architecture="64bit",
                environment_kind="system",
                environment_root="C:/Python",
                is_active=True,
                discovered_by=("current_process",),
                confidence="confirmed",
            ),),
            discovery_methods=("current_process",),
        )


@pytest.mark.asyncio
async def test_tool_is_static_read_and_returns_structured_result():
    tool = LocalSystemInspectTool(StaticInspector())
    definition = tool.get_definition()
    assert definition.read_only is True
    assert definition.effect_kind is ToolEffectKind.READ

    output = await tool.execute(
        LocalSystemInspectInput(),
        ToolExecutionContext(
            run_id="run-1",
            actor_id="actor-1",
            environment_id="demo",
            target_ids=(),
            attempt=1,
            workspace_root="D:/workspace",
        ),
    )
    assert output.data["environments"][0]["version"] == "3.13.5"
