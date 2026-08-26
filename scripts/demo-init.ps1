param(
    [string]$SshPassword
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$ComposeFile = Join-Path $Root "infra\demo\compose.yaml"
$RuntimeDir = Join-Path $Root ".fleetops\demo"
$KeyDir = Join-Path $RuntimeDir "keys"
$PrivateKey = Join-Path $KeyDir "id_ed25519"
$PublicKey = "$PrivateKey.pub"
$KnownHosts = Join-Path $RuntimeDir "known_hosts"
$CredentialStore = Join-Path $RuntimeDir "credentials.json"
$Services = @(
    [pscustomobject]@{ Name = "gateway-01"; Port = 2221 },
    [pscustomobject]@{ Name = "app-01"; Port = 2222 },
    [pscustomobject]@{ Name = "app-02"; Port = 2223 },
    [pscustomobject]@{ Name = "data-01"; Port = 2224 }
)

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw "Docker CLI is not available. Start Docker Desktop first."
}
if (-not (Get-Command ssh-keygen -ErrorAction SilentlyContinue)) {
    throw "Windows OpenSSH Client is required (ssh-keygen was not found)."
}
if (-not (Get-Command ssh -ErrorAction SilentlyContinue)) {
    throw "Windows OpenSSH Client is required (ssh was not found)."
}

$PasswordMode = -not [string]::IsNullOrWhiteSpace($SshPassword)

New-Item -ItemType Directory -Force -Path $KeyDir | Out-Null
if (-not (Test-Path -LiteralPath $PrivateKey)) {
    Write-Host "Generating a local demo-only SSH key..."
    & ssh-keygen -q -t ed25519 -N "" -f $PrivateKey
    if ($LASTEXITCODE -ne 0) {
        throw "ssh-keygen failed with exit code $LASTEXITCODE"
    }
}

$CredentialPayload = @{
    schema_version = 1
    credentials = @{
        "demo-ssh-key" = @{
            version = 1
            kind = "private_key"
            secret = $PrivateKey
        }
    }
} | ConvertTo-Json -Depth 5
[System.IO.File]::WriteAllText(
    $CredentialStore,
    $CredentialPayload,
    [System.Text.UTF8Encoding]::new($false)
)

Write-Host "Building and starting the four-node demo..."
& docker compose -f $ComposeFile up -d --build --force-recreate
if ($LASTEXITCODE -ne 0) {
    throw "docker compose up failed with exit code $LASTEXITCODE"
}

foreach ($Service in $Services) {
    $Healthy = $false
    for ($Attempt = 0; $Attempt -lt 60; $Attempt++) {
        $ContainerId = (& docker compose -f $ComposeFile ps -q $Service.Name | Out-String).Trim()
        if ($ContainerId) {
            $State = (& docker inspect --format "{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}" $ContainerId | Out-String).Trim()
            if ($State -eq "healthy") {
                $Healthy = $true
                break
            }
            if ($State -in @("exited", "dead")) {
                & docker compose -f $ComposeFile logs --no-color $Service.Name
                throw "$($Service.Name) stopped before becoming healthy."
            }
        }
        Start-Sleep -Seconds 1
    }
if (-not $Healthy) {
        & docker compose -f $ComposeFile logs --no-color $Service.Name
        throw "$($Service.Name) did not become healthy within 60 seconds."
    }
}

if ($PasswordMode) {
    Write-Host "Configuring local password SSH without persisting the password in Compose..."
    $ConfigurePassword = 'IFS= read -r password; password=$(printf "%s" "$password" | tr -d "\015"); printf "fleetops:%s\n" "$password" | chpasswd; sed -i "s/^PasswordAuthentication .*/PasswordAuthentication yes/" /etc/ssh/sshd_config; sed -i "/^AuthenticationMethods /d" /etc/ssh/sshd_config; pkill -HUP sshd'
    foreach ($Service in $Services) {
        $SshPassword | & docker compose -f $ComposeFile exec -T $Service.Name sh -c $ConfigurePassword
        if ($LASTEXITCODE -ne 0) {
            throw "Could not configure password SSH for $($Service.Name)."
        }
    }
}

Write-Host "Recording host keys through the trusted Docker control channel..."
$KnownHostLines = [System.Collections.Generic.List[string]]::new()
foreach ($Service in $Services) {
    $PublicHostKey = (& docker compose -f $ComposeFile exec -T $Service.Name cat /var/lib/fleetops-demo/ssh/ssh_host_ed25519_key.pub | Out-String).Trim()
    $Parts = $PublicHostKey -split "\s+"
    if ($Parts.Count -lt 2 -or $Parts[0] -ne "ssh-ed25519") {
        throw "Invalid host key returned by $($Service.Name)."
    }
    $KnownHostLines.Add("[127.0.0.1]:$($Service.Port) $($Parts[0]) $($Parts[1])")
    $Fingerprint = (& docker compose -f $ComposeFile exec -T $Service.Name ssh-keygen -lf /var/lib/fleetops-demo/ssh/ssh_host_ed25519_key.pub | Out-String).Trim()
    Write-Host "  $($Service.Name): $Fingerprint"
}
[System.IO.File]::WriteAllLines(
    $KnownHosts,
    $KnownHostLines,
    [System.Text.UTF8Encoding]::new($false)
)

if ($PasswordMode) {
    Write-Host "Password SSH was enabled for the local demo. Verify it through FleetOps before use."
}
else {
    Write-Host "Verifying strict host-key SSH access..."
    foreach ($Service in $Services) {
        & ssh -F NUL -i $PrivateKey -o BatchMode=yes -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=$KnownHosts" -p $Service.Port fleetops@127.0.0.1 "cat /etc/fleetops-demo/service.conf"
        if ($LASTEXITCODE -ne 0) {
            throw "Strict SSH verification failed for $($Service.Name)."
        }
    }
}

$Gateway = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:18080/" -TimeoutSec 5
if ($Gateway.StatusCode -ne 200) {
    throw "Gateway topology check failed."
}

Write-Host "FleetOps demo is ready. Gateway response: $($Gateway.Content)"
Write-Host "Inventory: infra\demo\inventory\demo.yaml"
Write-Host "Credential Store: .fleetops\demo\credentials.json"
Write-Host "Stop with: .\scripts\demo-down.ps1"
