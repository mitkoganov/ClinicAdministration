# MED-008 repair cycle (Codex finding): backup/restore was validated
# live in a terminal session but never persisted, so a review could not
# verify it had actually happened. Orchestrates the EXISTING backup/
# reset/restore/smoke scripts (never reimplementing their logic) against
# the ALREADY-RUNNING internal test environment, and writes a compact,
# deterministic, credential-free evidence report atomically at the end -
# whether the run passes or fails.
#
# Usage (stack must already be up and seeded - see docs/internal-testing.md):
#   pwsh -NoProfile -File .ai-workflow/scripts/run-backup-restore-validation.ps1 -EnvFile .env.test-environment
#
# DESTRUCTIVE to the internal test environment's current data (it resets
# and restores it) - never touches the normal developer database or the
# disposable integration-test service; targets only the exact named
# `postgres-test-env-data` volume, same as run-reset-test-environment.ps1
# itself (which this script calls).

param(
    [string]$EnvFile = ".env.test-environment",
    [string]$ReportPath = "reports/feature-med-008-internal-test-environment-e2e-stabilization/backup-restore-validation.md",
    [string]$PostgresUser = "clinic",
    [string]$PostgresDb = "clinic_admin"
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
. (Join-Path $PSScriptRoot "lib\Evidence.ps1")

function Invoke-EvidenceStep {
    param([string]$Name, [scriptblock]$Action)
    Write-Host "=== $Name ===" -ForegroundColor Cyan
    try {
        & $Action
        if ($LASTEXITCODE -and $LASTEXITCODE -ne 0) { throw "$Name exited with code $LASTEXITCODE" }
        return "PASS"
    } catch {
        Write-Host "FAILED: $Name - $($_.Exception.Message)" -ForegroundColor Red
        return "FAIL"
    }
}

$backupResult = "FAIL"
$backupSizeBytes = 0
$restoreResult = "FAIL"
$resetResult = "FAIL"
$postRestoreSmoke = $null

# Single evidence-finalization path (Codex repair finding, MED-008
# repair cycle, same gap audited from run-smoke-test.ps1) - the outer
# try/catch below guarantees the report-writing block after it is always
# reached, even if an unhandled exception interrupts the middle of this
# orchestration (every result variable already defaults to FAIL/0/null
# above, before this runs).
try {
    Push-Location $repoRoot
    try {
        $backupOutput = & pwsh -NoProfile -File ".ai-workflow/scripts/run-backup-test-environment.ps1" -EnvFile $EnvFile 2>&1
        $backupExit = $LASTEXITCODE
        $backupOutput | ForEach-Object { Write-Host $_ }
        $backupResult = if ($backupExit -eq 0) { "PASS" } else { "FAIL" }
        $sizeMatch = [regex]::Match(($backupOutput -join "`n"), '\((\d+) bytes\)')
        if ($sizeMatch.Success) { $backupSizeBytes = [int]$sizeMatch.Groups[1].Value }

        if ($backupResult -eq "PASS") {
            $resetOutput = & pwsh -NoProfile -File ".ai-workflow/scripts/run-reset-test-environment.ps1" -ConfirmReset -EnvFile $EnvFile 2>&1
            $resetExit = $LASTEXITCODE
            $resetOutput | ForEach-Object { Write-Host $_ }
            $resetResult = if ($resetExit -eq 0) { "PASS" } else { "FAIL" }
        }

        if ($resetResult -eq "PASS") {
            $latestBackup = Get-ChildItem -Path ".internal-test-backups" -Filter "*.sql" -ErrorAction SilentlyContinue |
                Sort-Object LastWriteTime -Descending | Select-Object -First 1
            if (-not $latestBackup) {
                Write-Host "No backup file found to restore." -ForegroundColor Red
            } else {
                $restoreOutput = & pwsh -NoProfile -File ".ai-workflow/scripts/run-restore-test-environment.ps1" `
                    -BackupFile $latestBackup.FullName -ConfirmRestore -EnvFile $EnvFile -PostgresUser $PostgresUser -PostgresDb $PostgresDb 2>&1
                $restoreExit = $LASTEXITCODE
                $restoreOutput | ForEach-Object { Write-Host $_ }
                $restoreResult = if ($restoreExit -eq 0) { "PASS" } else { "FAIL" }
            }
        }

        if ($restoreResult -eq "PASS") {
            $tempSmokeReport = Join-Path $repoRoot "reports\feature-med-008-internal-test-environment-e2e-stabilization\.post-restore-smoke.tmp.md"
            & pwsh -NoProfile -File ".ai-workflow/scripts/run-smoke-test.ps1" -EnvFile $EnvFile -ReportPath "reports/feature-med-008-internal-test-environment-e2e-stabilization/.post-restore-smoke.tmp.md" 2>&1 |
                ForEach-Object { Write-Host $_ }
            if (Test-Path $tempSmokeReport) {
                $smokeContent = Get-Content -Raw -Encoding utf8 -Path $tempSmokeReport
                $postRestoreSmoke = @{}
                $match = [regex]::Match($smokeContent, '```[^\r\n]*\r?\n(?<body>.*?)\r?\n```', [System.Text.RegularExpressions.RegexOptions]::Singleline)
                if ($match.Success) {
                    foreach ($line in ($match.Groups["body"].Value -split "`r?`n")) {
                        $parts = $line -split ":", 2
                        if ($parts.Count -eq 2) { $postRestoreSmoke[$parts[0].Trim()] = $parts[1].Trim() }
                    }
                }
                Remove-Item -LiteralPath $tempSmokeReport -Force
            }
        }
    } finally {
        Pop-Location
    }
} catch {
    Write-Host "BACKUP/RESTORE VALIDATION FAILED: $($_.Exception.Message)" -ForegroundColor Red
}

$overallResult = if ($backupResult -eq "PASS" -and $resetResult -eq "PASS" -and $restoreResult -eq "PASS" -and $postRestoreSmoke -and $postRestoreSmoke["overall_result"] -eq "PASS") { "PASS" } else { "FAIL" }

$fields = [ordered]@{
    evidence_type                          = "backup_restore"
    git_commit                             = Get-CurrentGitCommit -RepoRoot $repoRoot
    backup_result                          = $backupResult
    backup_file_nonempty                   = ($backupSizeBytes -gt 0)
    backup_size_bytes                      = $backupSizeBytes
    reset_result                           = $resetResult
    restore_result                         = $restoreResult
    migration_up_to_date_after_restore     = if ($postRestoreSmoke) { [bool]($postRestoreSmoke["migration_up_to_date"] -eq "true") } else { $false }
    login_after_restore                    = if ($postRestoreSmoke) { $postRestoreSmoke["login_result"] } else { "NOT_RUN" }
    patients_present_after_restore         = if ($postRestoreSmoke) { $postRestoreSmoke["patients_result"] } else { "NOT_RUN" }
    appointments_present_after_restore     = if ($postRestoreSmoke) { $postRestoreSmoke["appointments_result"] } else { "NOT_RUN" }
    notifications_present_after_restore    = if ($postRestoreSmoke) { $postRestoreSmoke["notification_result"] } else { "NOT_RUN" }
    post_restore_smoke_steps_total         = if ($postRestoreSmoke) { $postRestoreSmoke["steps_total"] } else { 0 }
    post_restore_smoke_steps_passed        = if ($postRestoreSmoke) { $postRestoreSmoke["steps_passed"] } else { 0 }
    post_restore_smoke_steps_failed        = if ($postRestoreSmoke) { $postRestoreSmoke["steps_failed"] } else { 0 }
    overall_result                         = $overallResult
    completed_at_utc                       = Get-UtcTimestamp
}

$body = [System.Collections.Generic.List[string]]::new()
$body.Add("# MED-008 backup/restore evidence")
$body.Add("")
$body.Add((New-MachineReadableSummaryBlock -Fields $fields))
$body.Add("")
$body.Add('Backup file identified only by size/nonempty check above - no filename, path, or DB password is recorded. `patients_present_after_restore`/`appointments_present_after_restore`/`notifications_present_after_restore` are the post-restore smoke test''s own endpoint-succeeds checks (see smoke-validation.md''s own field definitions) - a real HTTP round trip against the restored database, not an inference from source.')

$reportFullPath = Join-Path $repoRoot $ReportPath
Write-EvidenceReportAtomic -Path $reportFullPath -Content ($body -join "`n")
Write-Host "Backup/restore evidence written to $ReportPath" -ForegroundColor Cyan

if ($overallResult -ne "PASS") { exit 1 }
exit 0
