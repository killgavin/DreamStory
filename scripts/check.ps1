param(
    [switch]$SkipTests
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repoRoot ".venv\Scripts\python.exe"

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Create the project virtual environment before running checks: .venv\Scripts\python.exe"
}

Push-Location $repoRoot
try {
    if (-not $SkipTests) {
        $testTemp = Join-Path $repoRoot ".pytest-tmp"
        New-Item -ItemType Directory -Force -Path $testTemp | Out-Null
        $env:TEMP = $testTemp
        $env:TMP = $testTemp
        & $python -m pytest -q "--basetemp=$testTemp"
        if ($LASTEXITCODE -ne 0) {
            throw "pytest failed with exit code $LASTEXITCODE"
        }
    }
}
finally {
    Pop-Location
}
