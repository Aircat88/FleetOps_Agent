param(
    [switch]$Force
)

$ErrorActionPreference = "Stop"
if (-not $Force) {
    throw "Reset deletes demo host-key volumes. Re-run with -Force to confirm."
}

$Root = Split-Path -Parent $PSScriptRoot
$ComposeFile = Join-Path $Root "infra\demo\compose.yaml"
$KnownHosts = Join-Path $Root ".fleetops\demo\known_hosts"

& docker compose -f $ComposeFile down --volumes --remove-orphans
if ($LASTEXITCODE -ne 0) {
    throw "docker compose reset failed with exit code $LASTEXITCODE"
}
if (Test-Path -LiteralPath $KnownHosts) {
    Remove-Item -LiteralPath $KnownHosts -Force
}

& (Join-Path $PSScriptRoot "demo-init.ps1")
