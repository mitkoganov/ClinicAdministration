# MED-008: explicit, guarded reset of the internal test environment's
# Postgres data. DESTRUCTIVE by design - never runs as part of normal
# startup, never invoked implicitly by any other script.
#
# Safety guards (see tasks/current/task.md "Reset safety"):
#   - requires the explicit -ConfirmReset switch (no default that
#     silently proceeds);
#   - targets EXACTLY the named internal-test-environment volume
#     (clinic-admin-platform_postgres-test-env-data) - never a wildcard,
#     never `docker volume prune`, never the developer's own
#     `postgres-data` volume or the disposable `postgres-test` service;
#   - refuses outright unless the resolved compose project name matches
#     this repository's own project (a sanity check against having cd'd
#     into the wrong directory).
#
# Usage:
#   pwsh -NoProfile -File .ai-workflow/scripts/run-reset-test-environment.ps1 -ConfirmReset
#   pwsh -NoProfile -File .ai-workflow/scripts/run-reset-test-environment.ps1 -ConfirmReset -Seed
#   pwsh -NoProfile -File .ai-workflow/scripts/run-reset-test-environment.ps1 -ConfirmReset -Seed -EnvFile .env.test-environment
#
# -EnvFile (MED-008 repair cycle, Codex tooling finding): every Compose
# invocation below is wired to Compose's own native `--env-file` flag -
# `.env.test-environment` is NOT auto-loaded by Docker Compose (unlike a
# plain `.env`), so a missing/unwired --env-file was the actual defect a
# prior repair cycle's Codex review caught: this script (and every other
# Compose-invoking script in this repository) refuses outright, before
# starting anything, if the resolved path does not exist - never a silent
# fall-through to whatever happens to already be exported in the shell.

param(
    [switch]$ConfirmReset,
    [switch]$Seed,
    [string]$EnvFile = ".env.test-environment"
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path -LiteralPath $EnvFile)) {
    Write-Host "Refusing to proceed: env file '$EnvFile' does not exist. Copy .env.test-environment.example to $EnvFile and fill in every required value first - see docs/internal-testing.md." -ForegroundColor Red
    exit 1
}

$expectedProjectName = "clinic-admin-platform"
$expectedVolumeName = "$expectedProjectName`_postgres-test-env-data"
$composeArgs = @("--env-file", $EnvFile, "-f", "docker-compose.yml", "-f", "docker-compose.test-env.yml")

if (-not $ConfirmReset) {
    Write-Host "Refusing to reset: -ConfirmReset was not passed. This is a DESTRUCTIVE, explicit-opt-in-only operation." -ForegroundColor Red
    exit 1
}

Write-Host "This will DELETE all data in the internal test environment's Postgres volume:" -ForegroundColor Yellow
Write-Host "  $expectedVolumeName" -ForegroundColor Yellow
Write-Host "It will NOT touch the developer's own postgres-data volume or the disposable postgres-test service." -ForegroundColor Yellow

$projectName = (docker compose @composeArgs config --format json | ConvertFrom-Json).name
if ($projectName -ne $expectedProjectName) {
    Write-Host "Refusing to reset: resolved compose project name '$projectName' does not match the expected '$expectedProjectName'. Are you in the right directory?" -ForegroundColor Red
    exit 1
}

Write-Host "Stopping the internal test environment stack (containers only, volumes preserved for now)..."
docker compose @composeArgs --profile worker --profile seed down
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$volumeExists = docker volume ls --format "{{.Name}}" | Where-Object { $_ -eq $expectedVolumeName }
if ($volumeExists) {
    Write-Host "Removing EXACTLY the internal-test-environment volume: $expectedVolumeName"
    docker volume rm $expectedVolumeName
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} else {
    Write-Host "Volume '$expectedVolumeName' does not exist yet - nothing to remove."
}

Write-Host "Starting a fresh internal test environment (migration runner will re-apply the schema from scratch)..."
docker compose @composeArgs --profile worker up -d --build
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

if ($Seed) {
    Write-Host "Running the explicit seed step..."
    # `--build` is REQUIRED here (Codex repair finding, MED-008 repair
    # cycle): `docker compose run` never rebuilds an image on its own,
    # unlike `up --build` above - the `seed` service's own profile is
    # never active during that `up` call, so its image would otherwise
    # stay silently stale (built once, long ago) even after `backend`/
    # `worker` are rebuilt with current code, running an outdated
    # `app.seed` indefinitely with no error or warning of any kind.
    docker compose @composeArgs --profile seed run --build --rm seed
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

Write-Host "Internal test environment reset complete." -ForegroundColor Green
exit 0
