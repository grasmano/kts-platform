<#
.SYNOPSIS
  Runs locally the same mandatory checks as CI (.github/workflows/ci.yml, ARCHITECTURE section 12).

.DESCRIPTION
  Starts the dev PostgreSQL container if needed, then: ruff (lint and format), mypy,
  import contracts, pytest on PostgreSQL, pip-audit of both lock files, gitleaks on the Git
  history (Docker image). Stops at the first failing check.

  Run from the project root:  powershell -ExecutionPolicy Bypass -File tools/check.ps1
#>
[CmdletBinding()]
param([switch]$SkipAudit)

$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$bin = Join-Path $root ".venv\Scripts"
if (-not (Test-Path (Join-Path $bin "python.exe"))) { throw "Create the virtual environment first (.venv)." }

function Invoke-Step([string]$name, [scriptblock]$command) {
    Write-Output "== $name"
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & $command
    $code = $LASTEXITCODE
    $ErrorActionPreference = $prev
    if ($code -ne 0) { throw "$name failed (exit $code)." }
}

Push-Location -LiteralPath $root
try {
    Invoke-Step "postgres" { docker compose up -d --wait postgres }
    Invoke-Step "ruff check" { & "$bin\ruff.exe" check . }
    Invoke-Step "ruff format" { & "$bin\ruff.exe" format --check . }
    Invoke-Step "mypy" { & "$bin\mypy.exe" }
    Invoke-Step "import contracts" { & "$bin\lint-imports.exe" }
    Invoke-Step "pytest" { & "$bin\python.exe" -m pytest -q }
    if (-not $SkipAudit) {
        Invoke-Step "pip-audit pypi" { & "$bin\pip-audit.exe" --require-hashes --disable-pip -s pypi -r requirements.lock }
        Invoke-Step "pip-audit osv" { & "$bin\pip-audit.exe" --require-hashes --disable-pip -s osv -r requirements.lock }
        Invoke-Step "pip-audit pypi dev" { & "$bin\pip-audit.exe" --require-hashes --disable-pip -s pypi -r requirements-dev.lock }
        Invoke-Step "pip-audit osv dev" { & "$bin\pip-audit.exe" --require-hashes --disable-pip -s osv -r requirements-dev.lock }
    }
    # Git history only: the working tree holds ignored files (.env) that must not be scanned out.
    Invoke-Step "gitleaks" { docker run --rm -v "${root}:/repo" zricethezav/gitleaks:v8.30.1 git /repo --redact --no-banner }
    Write-Output "ALL CHECKS PASSED"
} finally {
    Pop-Location
}
