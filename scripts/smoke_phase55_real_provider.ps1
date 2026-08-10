param(
    [string]$Environment = "demo",
    [string]$Python = ".\.venv\Scripts\python.exe"
)

$ErrorActionPreference = "Stop"
$repo = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$smokeRoot = Join-Path $repo "tmp\phase55-real-$stamp"
$workspace = Join-Path $smokeRoot "workspace"
$data = Join-Path $smokeRoot "data"
New-Item -ItemType Directory -Force -Path $workspace, $data | Out-Null
Set-Content -LiteralPath (Join-Path $workspace "fixture.txt") -Value "FleetOps phase 5.5 smoke" -Encoding utf8

$env:FLEETOPS_APP_WORKSPACE_ROOT = $workspace
$env:FLEETOPS_APP_APP_DATA_ROOT = $data
$env:FLEETOPS_APP_SESSION_DB_PATH = Join-Path $data "sessions.sqlite3"
$env:FLEETOPS_APP_ARTIFACT_ROOT = Join-Path $data "artifacts"
$env:FLEETOPS_APP_MACHINE_CONFIG_PATH = Join-Path $data "machines.yaml"
$env:FLEETOPS_APP_CREDENTIAL_STORE_PATH = Join-Path $data "credentials.json"
$env:FLEETOPS_APP_AUDIT_PATH = Join-Path $data "audit\audit.jsonl"
$env:FLEETOPS_APP_TRACE_PATH = Join-Path $data "trace\runtime.jsonl"

Write-Host "[1/4] Online provider capability probe"
& $Python -m fleetops.console.cli doctor --environment $Environment --online
if ($LASTEXITCODE -ne 0) { throw "Online doctor failed" }

Write-Host "[2/4] Fake deterministic experience tests"
& $Python -m pytest tests/e2e/test_phase55_cli_experience.py tests/unit/console/test_turn_queue.py -q
if ($LASTEXITCODE -ne 0) { throw "Deterministic experience tests failed" }

Write-Host "[3/4] Real question, local workspace task, and queued follow-up"
Write-Host "[4/4] Real cancellation and continuation"
& $Python scripts\smoke_phase55_real_provider.py `
    --environment $Environment `
    --transcript-dir (Join-Path $data "transcripts")
if ($LASTEXITCODE -ne 0) { throw "Real scripted Console smoke failed" }

Write-Host "Smoke artifacts retained at $smokeRoot"
