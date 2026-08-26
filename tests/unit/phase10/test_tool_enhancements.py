from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from fleetops.application.ports.local_execution import LocalExecutionAction, LocalProcessObservation, LocalProcessStatus
from fleetops.application.ports.lsp import LspLocation, LspQuery, LspResult
from fleetops.config.lsp import LspSettings
from fleetops.application.services.verification_catalog import VerificationCatalog, VerificationCatalogError
from fleetops.infrastructure.lsp.manager import LspManager
from fleetops.infrastructure.search.brave_adapter import DisabledSearchAdapter
from fleetops.infrastructure.workspace.local_workspace import LocalWorkspace
from fleetops.testing.fake_ports import MemoryArtifactStore
from fleetops.tools.builtin.local_execute_readonly_commands import (
    LocalExecuteReadOnlyCommandsTool,
    LocalExecuteReadOnlyInput,
)
from fleetops.tools.builtin.lsp_query import LspQueryInput, LspQueryTool
from fleetops.tools.builtin.run_verification import RunVerificationInput, RunVerificationTool
from fleetops.tools.builtin.web_search import WebSearchInput, WebSearchTool
from fleetops.tools.core.types import ToolExecutionContext, ToolStatus


class _LocalExecution:
    async def start(self, execution):
        del execution
        return LocalProcessObservation(
            status=LocalProcessStatus.EXITED, exit_code=0, stdout="ok", duration_ms=4,
        )


class _Lsp:
    async def query(self, request):
        assert request.path == "src/app.py"
        return LspResult((LspLocation("src/app.py", 1, 0, name="app"),))

    async def close(self):
        return None


def _context(workspace_root: str) -> ToolExecutionContext:
    return ToolExecutionContext(
        run_id="run-1", actor_id="operator", environment_id="demo", target_ids=(), attempt=1,
        session_id="session-1", workspace_root=workspace_root,
        local_execution=SimpleNamespace(action=LocalExecutionAction.START),
    )


@pytest.mark.asyncio
async def test_structured_local_read_is_allowlisted_and_projects_process_fact(tmp_path):
    tool = LocalExecuteReadOnlyCommandsTool(_LocalExecution())
    request = LocalExecuteReadOnlyInput.model_validate({
        "commands": [{"executable": "git", "arguments": ["status"], "purpose": "inspect working tree"}],
    })

    outcome = await tool.execute(request, _context(str(tmp_path)))

    assert request.command_text == "'git' 'status'"
    assert outcome.status is ToolStatus.SUCCESS
    assert outcome.data["results"][0]["status"] == "completed"
    with pytest.raises(ValueError):
        LocalExecuteReadOnlyInput.model_validate({
            "commands": [{"executable": "curl", "arguments": ["https://example.com"], "purpose": "network"}],
        })


@pytest.mark.asyncio
async def test_declared_verification_rejects_undeclared_shell_and_creates_pass_fact(tmp_path):
    (tmp_path / "fleetops.verification.json").write_text(
        '{"schema_version":1,"commands":[{"id":"unit","kind":"test","command":"pytest -q","working_directory":".","timeout_seconds":30}]}',
        encoding="utf-8",
    )
    catalog = VerificationCatalog()
    declaration = catalog.resolve(str(tmp_path), command_id="unit", kind="test")
    assert declaration.command == "pytest -q"
    tool = RunVerificationTool(_LocalExecution(), catalog)
    outcome = await tool.execute(RunVerificationInput(kind="test", command_id="unit"), _context(str(tmp_path)))
    assert outcome.status is ToolStatus.SUCCESS
    assert outcome.verification is not None and outcome.verification.disposition == "passed"
    with pytest.raises(VerificationCatalogError) as error:
        catalog.resolve(str(tmp_path), command_id="unknown", kind="test")
    assert error.value.code == "verification_command_unknown"


@pytest.mark.asyncio
async def test_web_search_and_lsp_use_controlled_unavailable_or_port_results(tmp_path):
    search = WebSearchTool(DisabledSearchAdapter(), MemoryArtifactStore())
    search_outcome = await search.execute(WebSearchInput(query="FleetOps"), _context(str(tmp_path)))
    assert search_outcome.status is ToolStatus.FAILED
    assert search_outcome.error is not None and search_outcome.error.code == "search_provider_unavailable"

    workspace = LocalWorkspace(tmp_path)
    await workspace.create("src/app.py", "def app():\n    return 1\n")
    lsp = LspQueryTool(workspace, _Lsp(), max_source_bytes=10_000)
    lsp_outcome = await lsp.execute(
        LspQueryInput(operation="definition", path="src/app.py", line=1, character=4),
        _context(str(tmp_path)),
    )
    assert lsp_outcome.status is ToolStatus.SUCCESS
    assert lsp_outcome.data["locations"][0]["path"] == "src/app.py"


@pytest.mark.asyncio
async def test_workspace_symbol_without_a_path_queries_each_workspace_language(
    tmp_path, monkeypatch,
):
    (tmp_path / "service.py").write_text("def inventory(): pass\n", encoding="utf-8")
    (tmp_path / "client.ts").write_text("export const inventory = 1;\n", encoding="utf-8")
    manager = LspManager(LspSettings(enabled=True))
    requests: list[tuple[str, str]] = []

    class Server:
        def __init__(self, language: str) -> None:
            self.language = language
            self.lock = asyncio.Lock()

        async def start(self) -> None:
            return None

        async def request(self, method, params):
            requests.append((self.language, method))
            assert params == {"query": "inventory"}
            suffix = "service.py" if self.language == "python" else "client.ts"
            return [{
                "name": "inventory",
                "location": {
                    "uri": (tmp_path / suffix).as_uri(),
                    "range": {"start": {"line": 0, "character": 0}},
                },
            }]

    servers = {language: Server(language) for language in ("python", "typescript")}

    async def server(_root, language):
        return servers[language]

    monkeypatch.setattr(manager, "_server", server)
    result = await manager.query(LspQuery(
        operation="workspace_symbol", workspace_root=str(tmp_path), query="inventory",
    ))

    assert requests == [
        ("python", "workspace/symbol"),
        ("typescript", "workspace/symbol"),
    ]
    assert {location.path for location in result.locations} == {"service.py", "client.ts"}
