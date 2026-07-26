# FleetOps Agent

The repeatable local baseline has one entry point from the repository root:

```powershell
.\scripts\test.ps1
```

The script creates `.venv` with Python 3.13 when needed, installs the project
and its `test` extra, then runs every unit, contract, and Docker-independent
end-to-end test. The Phase 3 prerequisite baseline is currently 158 passed and
2 integration tests deselected by the explicit marker.

Tests requiring the real Docker SSH demo are isolated behind the explicit
`integration` marker and run only after `infra/demo` has been initialized:

```powershell
.\.venv\Scripts\python.exe -m pytest -m integration
```

The default model-visible Tool allowlist remains read-only. Phase 3 write
capabilities must not be added to `config/agents/fleetops.yaml` until all
prerequisite governance gates continue to pass.
