[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$repositoryRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$python = Join-Path $repositoryRoot ".venv\Scripts\python.exe"
$testRuntimeRoot = Join-Path $repositoryRoot (
    "tmp\test-runtime-" + [guid]::NewGuid().ToString("N")
)
$testExitCode = 1

try {
    New-Item -ItemType Directory -Force -Path $testRuntimeRoot | Out-Null
    $env:TEMP = $testRuntimeRoot
    $env:TMP = $testRuntimeRoot

    if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
        py -3.13 -m venv (Join-Path $repositoryRoot ".venv")
        if ($LASTEXITCODE -ne 0) {
            throw "Failed to create the project virtual environment"
        }
    }

    & $python -m pip install -e "${repositoryRoot}[test]"
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to install the project test baseline"
    }

    & $python -m pytest -m "not integration" `
        --basetemp (Join-Path $testRuntimeRoot "pytest-temp") `
        -o "cache_dir=$(Join-Path $testRuntimeRoot 'pytest-cache')"
    $testExitCode = $LASTEXITCODE
}
finally {
    if (Test-Path -LiteralPath $testRuntimeRoot) {
        Remove-Item -LiteralPath $testRuntimeRoot -Recurse -Force
    }
}

exit $testExitCode
