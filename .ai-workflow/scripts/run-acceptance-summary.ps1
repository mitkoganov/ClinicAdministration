# MED-008 repair cycle (Codex finding): aggregates the persisted
# MED-008 acceptance evidence reports (smoke/Playwright/backup-restore/
# runtime) plus migration/quality-gate evidence into one compact,
# deterministic acceptance-summary.md - the single file a reviewer (or
# run-review.ps1's own evidence-completeness check) can read to see
# whether every MED-008 acceptance gate is demonstrably PASS.
#
# Never re-runs any check itself - purely reads already-generated
# reports (see run-smoke-test.ps1/run-runtime-validation.ps1/
# run-backup-restore-validation.ps1's own -ReportPath support, and
# frontend's `npm run e2e:evidence`) and refuses (FAIL, never a
# fabricated PASS) if any required report is missing.
#
# Usage:
#   pwsh -NoProfile -File .ai-workflow/scripts/run-acceptance-summary.ps1

param(
    [string]$ReportPath = "reports/feature-med-008-internal-test-environment-e2e-stabilization/acceptance-summary.md"
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
. (Join-Path $PSScriptRoot "lib\Evidence.ps1")

function Get-OverallResult {
    param([string]$Path, [string]$Key = "overall_result")
    if (-not (Test-Path $Path)) { return "MISSING" }
    $content = Get-Content -Raw -Encoding utf8 -Path $Path
    $match = [regex]::Match($content, '```[^\r\n]*\r?\n(?<body>.*?)\r?\n```', [System.Text.RegularExpressions.RegexOptions]::Singleline)
    if (-not $match.Success) { return "MISSING" }
    foreach ($line in ($match.Groups["body"].Value -split "`r?`n")) {
        $parts = $line -split ":", 2
        if ($parts.Count -eq 2 -and $parts[0].Trim() -eq $Key) { return $parts[1].Trim() }
    }
    return "MISSING"
}

function Get-MigrationOverallResult {
    param([string]$Path)
    if (-not (Test-Path $Path)) { return "MISSING" }
    $content = Get-Content -Raw -Encoding utf8 -Path $Path
    $match = [regex]::Match($content, '```[^\r\n]*\r?\n(?<body>.*?)\r?\n```', [System.Text.RegularExpressions.RegexOptions]::Singleline)
    if (-not $match.Success) { return "MISSING" }
    $fields = @{}
    foreach ($line in ($match.Groups["body"].Value -split "`r?`n")) {
        $parts = $line -split ":", 2
        if ($parts.Count -eq 2) { $fields[$parts[0].Trim()] = $parts[1].Trim() }
    }
    $keys = @("upgrade_result", "downgrade_result", "reupgrade_result", "provider_exclusion_constraint", "room_exclusion_constraint")
    foreach ($k in $keys) {
        if ($fields[$k] -ne "PASS") { return "FAIL" }
    }
    return "PASS"
}

$evidenceDir = "reports\feature-med-008-internal-test-environment-e2e-stabilization"
$smokeResult = Get-OverallResult -Path (Join-Path $repoRoot "$evidenceDir\smoke-validation.md")
$playwrightResult = Get-OverallResult -Path (Join-Path $repoRoot "$evidenceDir\playwright-validation.md")
$backupRestoreResult = Get-OverallResult -Path (Join-Path $repoRoot "$evidenceDir\backup-restore-validation.md")
$runtimeResult = Get-OverallResult -Path (Join-Path $repoRoot "$evidenceDir\runtime-validation.md")
$migrationResult = Get-MigrationOverallResult -Path (Join-Path $repoRoot "reports\migration-validation-latest.md")
$qualityGatesResult = Get-OverallResult -Path (Join-Path $repoRoot "reports\quality-gates-latest.md")
$restartPersistenceResult = if ((Test-Path (Join-Path $repoRoot "$evidenceDir\runtime-validation.md"))) {
    $rtContent = Get-Content -Raw -Encoding utf8 -Path (Join-Path $repoRoot "$evidenceDir\runtime-validation.md")
    if ($rtContent -match "persistence_verified:\s*true") { "PASS" } else { "FAIL" }
} else { "MISSING" }

$allResults = @($smokeResult, $playwrightResult, $backupRestoreResult, $runtimeResult, $migrationResult, $qualityGatesResult, $restartPersistenceResult)
$overallResult = if ($allResults | Where-Object { $_ -ne "PASS" }) { "FAIL" } else { "PASS" }

# Blocker/critical defect counts are a manual judgment call per
# tasks/current/task.md's "Defect severity model" - zero here reflects
# that no open Blocker/Critical defect is known as of this run; this
# script does not (and cannot) discover new defects itself.
$blockerDefectsOpen = 0
$criticalDefectsOpen = 0

$fields = [ordered]@{
    task_id                       = "MED-008"
    git_commit                    = Get-CurrentGitCommit -RepoRoot $repoRoot
    smoke_result                  = $smokeResult
    playwright_result             = $playwrightResult
    backup_restore_result         = $backupRestoreResult
    runtime_result                = $runtimeResult
    restart_persistence_result    = $restartPersistenceResult
    migration_validation_result   = $migrationResult
    quality_gates_result          = $qualityGatesResult
    blocker_defects_open          = $blockerDefectsOpen
    critical_defects_open         = $criticalDefectsOpen
    overall_result                = $overallResult
    completed_at_utc              = Get-UtcTimestamp
}

$body = [System.Collections.Generic.List[string]]::new()
$body.Add("# MED-008 acceptance summary")
$body.Add("")
$body.Add((New-MachineReadableSummaryBlock -Fields $fields))
$body.Add("")
$body.Add("Aggregates reports/feature-med-008-internal-test-environment-e2e-stabilization/{smoke,playwright,backup-restore,runtime}-validation.md plus reports/migration-validation-latest.md and reports/quality-gates-latest.md - a MISSING value means the underlying report has not been generated yet for this commit, and is treated as a failure, never silently skipped.")

$reportFullPath = Join-Path $repoRoot $ReportPath
Write-EvidenceReportAtomic -Path $reportFullPath -Content ($body -join "`n")
Write-Host "Acceptance summary written to $ReportPath" -ForegroundColor Cyan

if ($overallResult -ne "PASS") { exit 1 }
exit 0
