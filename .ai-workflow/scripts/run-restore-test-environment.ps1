# MED-008: guarded restore of a backup produced by
# run-backup-test-environment.ps1 into the internal test environment's
# OWN Postgres instance. DESTRUCTIVE to the current internal-test
# database content (it is dropped and recreated) - never runs against
# the normal developer database, and requires the same explicit
# confirmation discipline as run-reset-test-environment.ps1.
#
# Usage:
#   pwsh -NoProfile -File .ai-workflow/scripts/run-restore-test-environment.ps1 `
#       -BackupFile .internal-test-backups/internal-test-backup-20260101T000000Z.sql -ConfirmRestore
#   pwsh -NoProfile -File .ai-workflow/scripts/run-restore-test-environment.ps1 `
#       -BackupFile <path> -ConfirmRestore -EnvFile .env.test-environment
#
# -EnvFile (MED-008 repair cycle, Codex tooling finding): wired to
# Compose's own native `--env-file` flag - see run-reset-test-
# environment.ps1's header comment for the full rationale.

param(
    [Parameter(Mandatory = $true)]
    [string]$BackupFile,
    [switch]$ConfirmRestore,
    [string]$PostgresUser = "clinic",
    [string]$PostgresDb = "clinic_admin",
    [string]$EnvFile = ".env.test-environment"
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path -LiteralPath $EnvFile)) {
    Write-Host "Refusing to proceed: env file '$EnvFile' does not exist. Copy .env.test-environment.example to $EnvFile and fill in every required value first - see docs/internal-testing.md." -ForegroundColor Red
    exit 1
}

$composeArgs = @("--env-file", $EnvFile, "-f", "docker-compose.yml", "-f", "docker-compose.test-env.yml")
$expectedProjectName = "clinic-admin-platform"

if (-not (Test-Path $BackupFile)) {
    Write-Host "Backup file not found: $BackupFile" -ForegroundColor Red
    exit 1
}

if (-not $ConfirmRestore) {
    Write-Host "Refusing to restore: -ConfirmRestore was not passed. This REPLACES all current data in the internal test environment's database." -ForegroundColor Red
    exit 1
}

$projectName = (docker compose @composeArgs config --format json | ConvertFrom-Json).name
if ($projectName -ne $expectedProjectName) {
    Write-Host "Refusing to restore: resolved compose project name '$projectName' does not match the expected '$expectedProjectName'. Are you in the right directory?" -ForegroundColor Red
    exit 1
}

Write-Host "Restoring '$BackupFile' into the internal test environment database '$PostgresDb'..." -ForegroundColor Yellow

Write-Host "Stopping backend/worker so they release their DB connections..."
docker compose @composeArgs --profile worker stop backend worker
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "Dropping and recreating '$PostgresDb'..."
docker compose @composeArgs exec -T postgres psql -U $PostgresUser -d postgres -c "DROP DATABASE IF EXISTS $PostgresDb;"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
docker compose @composeArgs exec -T postgres psql -U $PostgresUser -d postgres -c "CREATE DATABASE $PostgresDb OWNER $PostgresUser;"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "Loading the backup..."
Get-Content $BackupFile -Raw | docker compose @composeArgs exec -T postgres psql -U $PostgresUser -d $PostgresDb
if ($LASTEXITCODE -ne 0) {
    Write-Host "Restore failed while loading the backup (exit $LASTEXITCODE)." -ForegroundColor Red
    exit 1
}

Write-Host "Starting backend/worker back up against the restored database..."
docker compose @composeArgs --profile worker start backend worker
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Start-Sleep -Seconds 5

Write-Host "Verifying migration head via /ready..."
try {
    $ready = Invoke-RestMethod -Uri "http://127.0.0.1:8000/ready" -TimeoutSec 15
} catch {
    Write-Host "Could not reach /ready after restore: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
if (-not $ready.migration_up_to_date) {
    Write-Host "Restore completed, but migration_up_to_date is false after restart - investigate before trusting this environment." -ForegroundColor Red
    exit 1
}

Write-Host "Restore succeeded. Migration head confirmed current. Run run-smoke-test.ps1 next to verify login and data." -ForegroundColor Green
exit 0
