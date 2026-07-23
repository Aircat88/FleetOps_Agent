param()

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$ComposeFile = Join-Path $Root "infra\demo\compose.yaml"
$PublicKey = Join-Path $Root ".fleetops\demo\keys\id_ed25519.pub"
$KnownHosts = Join-Path $Root ".fleetops\demo\known_hosts"

if (-not (Test-Path -LiteralPath $PublicKey) -or -not (Test-Path -LiteralPath $KnownHosts)) {
    throw "The demo is not initialized. Run .\scripts\demo-init.ps1 first."
}

& docker compose -f $ComposeFile up -d --wait --wait-timeout 60
if ($LASTEXITCODE -ne 0) {
    throw "docker compose up failed with exit code $LASTEXITCODE"
}

& (Join-Path $PSScriptRoot "demo-status.ps1")
