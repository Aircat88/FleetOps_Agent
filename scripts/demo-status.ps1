param()

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$ComposeFile = Join-Path $Root "infra\demo\compose.yaml"

& docker compose -f $ComposeFile ps
if ($LASTEXITCODE -ne 0) {
    throw "docker compose ps failed with exit code $LASTEXITCODE"
}

$ContainerIds = @(& docker compose -f $ComposeFile ps -q) | Where-Object { $_ }
if ($ContainerIds.Count -gt 0) {
    & docker stats --no-stream $ContainerIds
}

try {
    $Response = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:18080/" -TimeoutSec 3
    Write-Host "Gateway topology response: $($Response.Content)"
}
catch {
    Write-Warning "Gateway topology endpoint is not ready: $($_.Exception.Message)"
}
