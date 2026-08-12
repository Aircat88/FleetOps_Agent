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
$pytestRuntime = Join-Path $smokeRoot "pytest-runtime"
New-Item -ItemType Directory -Force -Path $workspace, $data, $pytestRuntime | Out-Null
[System.IO.File]::WriteAllText(
    (Join-Path $workspace "fixture.txt"),
    "FleetOps phase 5.5 smoke`n",
    (New-Object System.Text.UTF8Encoding($false))
)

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
$env:TEMP = $pytestRuntime
$env:TMP = $pytestRuntime
& $Python -m pytest tests/e2e/test_phase55_cli_experience.py tests/unit/console `
    --basetemp (Join-Path $pytestRuntime "pytest-temp") `
    -o "cache_dir=$(Join-Path $pytestRuntime 'pytest-cache')" `
    -q
if ($LASTEXITCODE -ne 0) { throw "Deterministic experience tests failed" }

Write-Host "[3/4] Real question, local workspace task, and queued follow-up"
Write-Host "[4/4] Real cancellation and continuation"
$smokeOutput = @(& $Python scripts\smoke_phase55_real_provider.py `
    --environment $Environment `
    --transcript-dir (Join-Path $data "transcripts") `
    --workspace $workspace `
    --state-output (Join-Path $data "smoke-state.json") 2>&1)
$smokeExitCode = $LASTEXITCODE
$smokeOutput | ForEach-Object { Write-Host $_ }
if ($smokeExitCode -ne 0) { throw "Real scripted Console smoke failed" }

$markerNames = @(
    "SMOKE_PROVIDER_REQUEST", "SMOKE_STREAM", "SMOKE_TOOL_CALL",
    "SMOKE_TOOL_TERMINAL", "SMOKE_RUN_TERMINAL", "SMOKE_SESSION",
    "SMOKE_VERIFICATION", "SMOKE_APPROVAL_RESUME", "SMOKE_RESULT"
)
$markers = @{}
foreach ($name in $markerNames) {
    $matches = @($smokeOutput | Where-Object { $_ -match "^$name(?: |$)" })
    if ($matches.Count -ne 1) {
        throw "Expected exactly one $name marker, found $($matches.Count)"
    }
    $markers[$name] = [string]$matches[0]
}
if ($markers.SMOKE_PROVIDER_REQUEST -notmatch '^SMOKE_PROVIDER_REQUEST request_id=(\S+)$') {
    throw "Provider marker is invalid"
}
if ($markers.SMOKE_STREAM -notmatch '^SMOKE_STREAM delta_count=(\d+)$' -or [int]$Matches[1] -lt 2) {
    throw "Stream marker is invalid or has fewer than two deltas"
}
if ($markers.SMOKE_TOOL_CALL -notmatch '^SMOKE_TOOL_CALL call_id=(\S+) name=(\S+)$') {
    throw "Tool call marker is invalid"
}
$toolCallId = $Matches[1]
if ($markers.SMOKE_TOOL_TERMINAL -notmatch '^SMOKE_TOOL_TERMINAL call_id=(\S+) status=succeeded$') {
    throw "Tool terminal marker is invalid"
}
if ($Matches[1] -ne $toolCallId) { throw "Tool call IDs do not match" }
if ($markers.SMOKE_RUN_TERMINAL -notmatch '^SMOKE_RUN_TERMINAL run_id=(\S+) status=completed$') {
    throw "Run terminal marker is invalid"
}
if ($markers.SMOKE_SESSION -notmatch '^SMOKE_SESSION session_id=(\S+) revision=(\d+)$') {
    throw "Session marker is invalid"
}
if ($markers.SMOKE_VERIFICATION -notmatch '^SMOKE_VERIFICATION path=(.+) content_sha256=([0-9a-f]{64})$') {
    throw "Verification marker is invalid"
}
$verificationPath = $Matches[1]
$expectedHash = $Matches[2]
if (-not (Test-Path -LiteralPath $verificationPath -PathType Leaf)) {
    throw "Verification file does not exist: $verificationPath"
}
$actualHash = (Get-FileHash -LiteralPath $verificationPath -Algorithm SHA256).Hash.ToLowerInvariant()
if ($actualHash -ne $expectedHash) { throw "Verification content hash does not match" }
if ($markers.SMOKE_APPROVAL_RESUME -notmatch '^SMOKE_APPROVAL_RESUME call_id=(\S+) source_run=(\S+) operation_run=(\S+) llm_calls=(\d+)$') {
    throw "PreparedAction approval resume marker is invalid"
}
$sourceRun = $Matches[2]
$operationRun = $Matches[3]
$approvalLlmCalls = [int]$Matches[4]
if ($sourceRun -eq $operationRun) {
    throw "PreparedAction resume did not cross the approval Run boundary"
}
if ($approvalLlmCalls -lt 1) { throw "Approval Run made no model call" }
if ($markers.SMOKE_RESULT -ne 'SMOKE_RESULT PASS') { throw "Smoke did not pass" }

Write-Host "Smoke artifacts retained at $smokeRoot"
