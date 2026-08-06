# FleetOps Agent

The FleetOps product has one supported command-line entry point:

```powershell
.\.venv\Scripts\fleetops-console.exe --environment demo
```

It opens the permanent FleetOps Operator Console with the 1/2/3 startup menu,
formal multi-turn Sessions, conversation history, debug observation, and the
Phase 3 `/approve` and `/deny` flow. See `fleetops/console/README.md` for the
complete operator contract. No other product or test-specific CLI entry point
is maintained. Every Console Session writes a detailed incremental JSONL record
to `conversation_history/` (or the directory selected with `--transcript-dir`).

The repeatable local test baseline has one entry point from the repository root:

```powershell
.\scripts\test.ps1
```

The script creates `.venv` with Python 3.13 when needed, installs the project
and its `test` extra, then runs every unit, contract, and Docker-independent
end-to-end test. Tests requiring the real Docker SSH demo are isolated behind
the explicit `integration` marker and run only after `infra/demo` has been
initialized:

```powershell
.\.venv\Scripts\python.exe -m pytest -m integration
```

Phase 3 controlled writes are enabled only through a frozen ActionPlan,
declarative Policy, typed approval, one-time authorization, canary execution,
verification, Evidence, and Audit. Remote writes use a structured absolute
executable, argv, and restricted elevation mode; approval, Policy analysis, and
execution all consume the same canonical rendering. Verification can either run
a read-only argv command or assert the captured result of a prior write step.
