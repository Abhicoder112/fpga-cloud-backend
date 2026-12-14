<#
.SYNOPSIS
  Windows PowerShell 5.1 equivalent of scripts/verify.sh.

.DESCRIPTION
  1. Creates .venv (Python 3.11 via the 'py' launcher) and installs requirements-dev.txt
  2. Runs the unit/API tests (no database)             -> reports\unit.xml
  3. Starts a throwaway PostgreSQL with Docker Desktop, applies the migration, sets a RANDOM
     password for the fpga_cloud_app role, runs the integration tests -> reports\integration.xml
  4. Prints a PASSED / FAILED / NOT EXECUTED summary (skipped tests are never counted as passed)
  5. Exports the OpenAPI document with scripts\export_openapi.py
  6. Removes the database container (unless -KeepDatabase)

  The script never claims success by itself: read reports\summary.md. A failing step does not stop
  the later steps, so you get one complete picture; the exit code is 1 if any step failed.

.EXAMPLE
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\verify.ps1
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\verify.ps1 -KeepDatabase

.NOTES
  STATUS: written without access to Windows or PowerShell. NOT EXECUTED.
  Run it from a normal powershell.exe console (not the ISE: the ISE turns native stderr output into errors).
  No secrets are stored: the role password is random, kept in memory, and the session variables are
  removed afterwards. The compose file's postgres password is a throwaway bound to 127.0.0.1 only.
  This file is intentionally pure ASCII (PowerShell 5.1 reads BOM-less scripts as ANSI).
#>
[CmdletBinding()]
param(
    [string]$PythonVersion = '3.11',
    [switch]$KeepDatabase,
    [switch]$SkipUnit,
    [switch]$SkipIntegration
)

Set-StrictMode -Version 2.0
# Native programs are checked through $LASTEXITCODE (see Invoke-Native), not through error records.
$ErrorActionPreference = 'Continue'

$Backend = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $Backend
$Reports = Join-Path $Backend 'reports'
New-Item -ItemType Directory -Force -Path $Reports | Out-Null

function Invoke-Native {
    param(
        [Parameter(Mandatory = $true)][string]$Description,
        [Parameter(Mandatory = $true)][scriptblock]$Command,
        [switch]$AllowFailure
    )
    Write-Host ''
    Write-Host "== $Description"
    $global:LASTEXITCODE = 0
    & $Command | Out-Host
    $code = $LASTEXITCODE
    if ($code -ne 0 -and -not $AllowFailure) { throw "FAILED (exit code $code): $Description" }
    return $code
}

function New-RandomPassword {
    $chars = 'abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789'
    return -join (1..28 | ForEach-Object { $chars[(Get-Random -Maximum $chars.Length)] })
}

# ---- prerequisites ---------------------------------------------------------------------------------------
if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
    throw "The Python launcher 'py' was not found. Install Python $PythonVersion (64-bit) from python.org with the 'py launcher' option."
}
& py "-$PythonVersion" --version
if ($LASTEXITCODE -ne 0) { throw "Python $PythonVersion is not installed (see: py -0p)." }

$VenvPython = Join-Path $Backend '.venv\Scripts\python.exe'
$compose = @('compose', '-f', 'docker-compose.test.yml')
$psql = @('exec', '-T', 'db', 'psql', '-U', 'postgres', '-d', 'fpga_cloud_test', '-v', 'ON_ERROR_STOP=1')
$failures = New-Object System.Collections.ArrayList
$dbStarted = $false

try {
    # ---- 1. virtual environment and pinned dependencies --------------------------------------------------
    if (-not (Test-Path -LiteralPath $VenvPython)) {
        Invoke-Native 'Create virtual environment .venv' { & py "-$PythonVersion" -m venv .venv } | Out-Null
    }
    $env:PYTHONUTF8 = '1'   # Python reads and writes UTF-8 by default (Windows would use cp1252)
    Invoke-Native 'Upgrade pip' { & $VenvPython -m pip install --upgrade pip } | Out-Null
    Invoke-Native 'Install requirements-dev.txt (exact pins)' { & $VenvPython -m pip install -r requirements-dev.txt } | Out-Null
    $pipCheck = Invoke-Native 'pip check (dependency consistency)' { & $VenvPython -m pip check } -AllowFailure
    if ($pipCheck -ne 0) { [void]$failures.Add('pip check reported problems') }
    # 'pip freeze >' would write UTF-16 in Windows PowerShell 5.1; Out-File -Encoding ascii avoids that.
    & $VenvPython -m pip freeze | Out-File -FilePath (Join-Path $Reports 'pip-freeze.txt') -Encoding ascii

    # ---- 2. unit and API tests --------------------------------------------------------------------------------
    if (-not $SkipUnit) {
        $unitExit = Invoke-Native 'Unit and API tests (no database)' {
            & $VenvPython -m pytest -m "not integration" -ra --junitxml=reports\unit.xml
        } -AllowFailure
        if ($unitExit -ne 0) { [void]$failures.Add("unit/API tests exited with code $unitExit") }
    }

    # ---- 3. throwaway PostgreSQL + integration tests ----------------------------------------------------------
    if (-not $SkipIntegration) {
        Invoke-Native 'Docker Desktop is reachable' { & docker version --format '{{.Server.Version}}' } | Out-Null
        Invoke-Native 'Remove any previous test database container' { & docker @compose down -v } -AllowFailure | Out-Null
        Invoke-Native 'Start PostgreSQL (waits for its health check)' { & docker @compose up -d --wait } | Out-Null
        $dbStarted = $true

        # Copy the SQL files into the container and run them with psql -f. Piping files through the
        # PowerShell pipeline would re-encode them (ASCII by default in 5.1), so we do not do that.
        Invoke-Native 'Copy SQL files into the container' {
            & docker @compose cp 'tests\integration\local_auth_stub.sql' 'db:/tmp/local_auth_stub.sql'
            if ($LASTEXITCODE -eq 0) { & docker @compose cp 'migrations\001_init.sql' 'db:/tmp/001_init.sql' }
        } | Out-Null
        Invoke-Native 'Apply the auth.users stub (plain PostgreSQL only)' { & docker @compose @psql -f /tmp/local_auth_stub.sql } | Out-Null
        Invoke-Native 'Apply migrations/001_init.sql' { & docker @compose @psql -f /tmp/001_init.sql } | Out-Null

        $roleSecret = New-RandomPassword
        $alter = "ALTER ROLE fpga_cloud_app WITH PASSWORD '$roleSecret'"
        Invoke-Native 'Set a random password for the fpga_cloud_app role (local only)' { & docker @compose @psql -c $alter } | Out-Null

        $env:TEST_DATABASE_URL = "postgresql+asyncpg://fpga_cloud_app:$roleSecret@127.0.0.1:55432/fpga_cloud_test"
        $env:TEST_ADMIN_DATABASE_URL = 'postgresql+asyncpg://postgres:admin-test-only@127.0.0.1:55432/fpga_cloud_test'
        $env:TEST_DATABASE_SSL_MODE = 'disable'
        $integrationExit = Invoke-Native 'Integration tests (real PostgreSQL)' {
            & $VenvPython -m pytest -m integration -ra --junitxml=reports\integration.xml
        } -AllowFailure
        if ($integrationExit -ne 0) { [void]$failures.Add("integration tests exited with code $integrationExit") }
    }

    # ---- 4. honest summary ---------------------------------------------------------------------------------------
    $summaryExit = Invoke-Native 'Summary: PASSED / FAILED / NOT EXECUTED' {
        & $VenvPython scripts\summarize_junit.py reports\unit.xml reports\integration.xml --out reports\summary.md
    } -AllowFailure
    if ($summaryExit -ne 0) { [void]$failures.Add('at least one test failed or errored (see summary above)') }

    # ---- 5. OpenAPI export (offline, from the application object) ------------------------------------------------
    $openApiExit = Invoke-Native 'OpenAPI export' { & $VenvPython scripts\export_openapi.py } -AllowFailure
    if ($openApiExit -ne 0) { [void]$failures.Add('OpenAPI export failed') }
}
catch {
    [void]$failures.Add($_.Exception.Message)
}
finally {
    foreach ($name in 'TEST_DATABASE_URL', 'TEST_ADMIN_DATABASE_URL', 'TEST_DATABASE_SSL_MODE') {
        Remove-Item -Path "Env:\$name" -ErrorAction SilentlyContinue
    }
    $roleSecret = $null
    if ($dbStarted -and -not $KeepDatabase) {
        & docker @compose down -v | Out-Host
    }
    elseif ($dbStarted) {
        Write-Host 'Database container left running (-KeepDatabase). Remove it with: docker compose -f docker-compose.test.yml down -v'
    }
}

Write-Host ''
if ($failures.Count -gt 0) {
    Write-Host 'PROBLEMS:' -ForegroundColor Red
    foreach ($f in $failures) { Write-Host "  - $f" -ForegroundColor Red }
    Write-Host 'Results: reports\summary.md, reports\unit.xml, reports\integration.xml. Report failures; do not edit tests to make them pass.'
    exit 1
}
Write-Host 'All steps exited with code 0. The authoritative counts (including NOT EXECUTED) are in reports\summary.md.'
exit 0
