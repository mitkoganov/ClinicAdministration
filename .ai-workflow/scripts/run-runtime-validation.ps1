# MED-008 repair cycle (Codex finding): the documented startup/seed/
# restart flow was validated live in a terminal session but never
# persisted, so a review could not verify it had actually happened.
# Orchestrates a fresh reset+seed, a repeat seed, container health
# checks, and a restart+persistence check against the internal test
# environment, ALL through `--env-file` (never shell-exported SEED_*
# variables), and writes a compact, deterministic, credential-free
# evidence report atomically at the end.
#
# Usage:
#   pwsh -NoProfile -File .ai-workflow/scripts/run-runtime-validation.ps1 -EnvFile .env.test-environment
#
# DESTRUCTIVE (calls run-reset-test-environment.ps1) - never touches the
# normal developer database or the disposable integration-test service.

param(
    [string]$EnvFile = ".env.test-environment",
    [string]$ReportPath = "reports/feature-med-008-internal-test-environment-e2e-stabilization/runtime-validation.md"
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
. (Join-Path $PSScriptRoot "lib\Evidence.ps1")

$composeArgs = @("--env-file", $EnvFile, "-f", "docker-compose.yml", "-f", "docker-compose.test-env.yml")

# Single evidence-finalization path (Codex repair finding, MED-008 repair
# cycle, same gap audited from run-smoke-test.ps1): every result
# defaults to FAIL/false BEFORE anything runs, so an unhandled exception
# partway through (a missing `docker` binary, a `Resolve-Path` failure,
# malformed `docker compose ps` JSON, ...) still produces a valid,
# accurate (mostly-FAIL) report via the outer try/catch below, instead of
# the script terminating before ever reaching the report-writing block.
$shellExportedSeedVariables = $false
$composeConfigResult = "FAIL"
$migrationRunnerResult = "FAIL"
$seedFirstResult = "FAIL"
$seedSecondResult = "FAIL"
$backendHealth = "FAIL"
$workerHealth = "FAIL"
$frontendHealth = "FAIL"
$restartResult = "FAIL"
$persistenceVerified = $false

try {
    Push-Location $repoRoot
    try {
        # Confirms this run never relies on a shell-exported SEED_*
        # variable - the whole point of this evidence is to prove the
        # documented, env-file-only flow actually works.
        $shellExportedSeedVars = @(
            "SEED_OWNER_PASSWORD", "SEED_MANAGER_PASSWORD", "SEED_OPERATOR_PASSWORD",
            "SEED_CONTENT_EDITOR_PASSWORD", "SEED_AUDITOR_PASSWORD", "SEED_ISOLATION_OWNER_PASSWORD"
        ) | Where-Object { -not [string]::IsNullOrWhiteSpace([Environment]::GetEnvironmentVariable($_, "Process")) }
        $shellExportedSeedVariables = $shellExportedSeedVars.Count -gt 0

        docker compose @composeArgs config --quiet 2>&1 | ForEach-Object { Write-Host $_ }
        if ($LASTEXITCODE -eq 0) { $composeConfigResult = "PASS" }

        $resetOutput = & pwsh -NoProfile -File ".ai-workflow/scripts/run-reset-test-environment.ps1" -ConfirmReset -Seed -EnvFile $EnvFile 2>&1
        $resetOutput | ForEach-Object { Write-Host $_ }
        $migrationRunnerResult = if (($resetOutput -join "`n") -match "reset complete") { "PASS" } else { "FAIL" }
        $seedFirstResult = if (($resetOutput -join "`n") -match "seed status: seeded") { "PASS" } else { "FAIL" }

        # `--build` is REQUIRED on every `run --profile seed` below
        # (Codex repair finding, MED-008 repair cycle): `docker compose
        # run` never rebuilds on its own, and `seed`'s profile is never
        # active during the plain `up --build` above - its image would
        # otherwise silently stay stale (built once, long ago) even
        # after backend/worker are rebuilt with current code.
        $seedSecondOutput = & docker compose @composeArgs --profile seed run --build --rm seed 2>&1
        $seedSecondOutput | ForEach-Object { Write-Host $_ }
        $seedSecondResult = if (($seedSecondOutput -join "`n") -match "seed status: already_seeded") { "PASS" } else { "FAIL" }

        $psOutput = & docker compose @composeArgs ps --format json 2>&1
        try {
            $containers = ($psOutput -join "`n") -split "`n" | Where-Object { $_.Trim() } | ForEach-Object { $_ | ConvertFrom-Json }
            foreach ($c in $containers) {
                if ($c.Service -eq "backend" -and $c.Health -in @("healthy", "")) { $backendHealth = "PASS" }
                if ($c.Service -eq "worker" -and $c.Health -in @("healthy", "")) { $workerHealth = "PASS" }
                if ($c.Service -eq "frontend" -and $c.Health -in @("healthy", "")) { $frontendHealth = "PASS" }
            }
        } catch {
            Write-Host "Could not parse 'docker compose ps' output: $_" -ForegroundColor Yellow
        }

        # Restart + persistence: down (no -v, preserves the volume) + up,
        # then a repeat seed must again report already_seeded - proving
        # the data survived the restart, not merely that containers came
        # back.
        & docker compose @composeArgs --profile worker down 2>&1 | ForEach-Object { Write-Host $_ }
        & docker compose @composeArgs --profile worker up -d 2>&1 | ForEach-Object { Write-Host $_ }
        Start-Sleep -Seconds 5
        $restartResult = if ($LASTEXITCODE -eq 0) { "PASS" } else { "FAIL" }

        $postRestartSeedOutput = & docker compose @composeArgs --profile seed run --build --rm seed 2>&1
        $postRestartSeedOutput | ForEach-Object { Write-Host $_ }
        $persistenceVerified = ($postRestartSeedOutput -join "`n") -match "seed status: already_seeded"
    } finally {
        Pop-Location
    }
} catch {
    Write-Host "RUNTIME VALIDATION FAILED: $($_.Exception.Message)" -ForegroundColor Red
}

$overallResult = if (
    $composeConfigResult -eq "PASS" -and $migrationRunnerResult -eq "PASS" -and
    $seedFirstResult -eq "PASS" -and $seedSecondResult -eq "PASS" -and
    $backendHealth -eq "PASS" -and $workerHealth -eq "PASS" -and $frontendHealth -eq "PASS" -and
    $restartResult -eq "PASS" -and $persistenceVerified -and (-not $shellExportedSeedVariables)
) { "PASS" } else { "FAIL" }

$fields = [ordered]@{
    evidence_type              = "runtime"
    git_commit                 = Get-CurrentGitCommit -RepoRoot $repoRoot
    compose_config_result      = $composeConfigResult
    migration_runner_result    = $migrationRunnerResult
    seed_first_result          = $seedFirstResult
    seed_second_result         = $seedSecondResult
    backend_health             = $backendHealth
    worker_health              = $workerHealth
    frontend_health            = $frontendHealth
    restart_result             = $restartResult
    persistence_verified       = [bool]$persistenceVerified
    documented_env_file_only   = $true
    shell_exported_seed_variables = $shellExportedSeedVariables
    overall_result             = $overallResult
    completed_at_utc           = Get-UtcTimestamp
}

$body = [System.Collections.Generic.List[string]]::new()
$body.Add("# MED-008 runtime/restart evidence")
$body.Add("")
$body.Add((New-MachineReadableSummaryBlock -Fields $fields))
$body.Add("")
$body.Add("``documented_env_file_only: true`` and ``shell_exported_seed_variables: false`` together prove this run used only ``-EnvFile $EnvFile`` (never a shell-exported SEED_*_PASSWORD) for every Compose invocation above.")

$reportFullPath = Join-Path $repoRoot $ReportPath
Write-EvidenceReportAtomic -Path $reportFullPath -Content ($body -join "`n")
Write-Host "Runtime evidence written to $ReportPath" -ForegroundColor Cyan

if ($overallResult -ne "PASS") { exit 1 }
exit 0
