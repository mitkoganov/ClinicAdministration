# MED-008: reproducible pg_dump-based backup of the internal test
# environment's Postgres database - internal-test-only, never presented
# as a production backup strategy (see docs/internal-testing.md).
#
# Requirements satisfied:
#   - timestamped output filename;
#   - no credentials in the filename or in this script's own log output
#     (pg_dump runs INSIDE the postgres container via `docker compose
#     exec`, using the container's own already-configured
#     POSTGRES_USER/POSTGRES_DB - no password is ever passed on this
#     script's command line);
#   - output written to .internal-test-backups/, which is gitignored
#     (see .gitignore) - never a tracked path;
#   - non-zero exit on failure;
#   - verifies the produced file is non-empty.
#
# Usage:
#   pwsh -NoProfile -File .ai-workflow/scripts/run-backup-test-environment.ps1
#   pwsh -NoProfile -File .ai-workflow/scripts/run-backup-test-environment.ps1 -EnvFile .env.test-environment
#
# -EnvFile (MED-008 repair cycle, Codex tooling finding): wired to
# Compose's own native `--env-file` flag - see run-reset-test-
# environment.ps1's header comment for the full rationale.

param(
    [string]$OutputDirectory = ".internal-test-backups",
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

if (-not (Test-Path $OutputDirectory)) {
    New-Item -ItemType Directory -Path $OutputDirectory -Force | Out-Null
}

$timestamp = (docker compose @composeArgs exec -T postgres date -u "+%Y%m%dT%H%M%SZ").Trim()
if (-not $timestamp) {
    Write-Host "Could not resolve a timestamp from the postgres container - is the internal test environment running?" -ForegroundColor Red
    exit 1
}

$outputFile = Join-Path $OutputDirectory "internal-test-backup-$timestamp.sql"
Write-Host "Backing up '$PostgresDb' to $outputFile ..."

docker compose @composeArgs exec -T postgres pg_dump -U $PostgresUser $PostgresDb | Out-File -FilePath $outputFile -Encoding utf8
if ($LASTEXITCODE -ne 0) {
    Write-Host "pg_dump failed (exit $LASTEXITCODE)." -ForegroundColor Red
    exit 1
}

$fileInfo = Get-Item $outputFile -ErrorAction SilentlyContinue
if (-not $fileInfo -or $fileInfo.Length -eq 0) {
    Write-Host "Backup file is missing or empty - treating as a failure." -ForegroundColor Red
    exit 1
}

Write-Host "Backup succeeded: $outputFile ($($fileInfo.Length) bytes)" -ForegroundColor Green
exit 0
