# MED-008 repair cycle (Codex finding): explicit, sourced defect-count
# evidence for reports/.../acceptance-summary.md - never hardcoded.
#
# run-acceptance-summary.ps1 previously wrote `blocker_defects_open = 0`
# and `critical_defects_open = 0` as script-level literals, with no
# provenance and no way for the summary to fail if that count was ever
# actually unknown. This script is the explicit, machine-readable evidence
# report acceptance-summary.md now REQUIRES (via -DefectEvidencePath) - it
# never manufactures a zero itself: every count and the assessment source
# are mandatory caller-supplied parameters, validated as non-negative
# integers, and written verbatim with the provenance that produced them.
#
# Usage:
#   pwsh -NoProfile -File .ai-workflow/scripts/run-defect-summary.ps1 `
#     -BlockerDefectsOpen 0 -CriticalDefectsOpen 0 -MajorDefectsOpen 0 -MinorDefectsOpen 0 `
#     -Source "pre-review engineering assessment after full quality and acceptance validation" `
#     -AssessedBy "Claude Code" -AssessmentMethod "manual review of Codex findings, task acceptance criteria, and test/evidence results"

param(
    [Parameter(Mandatory)][int]$BlockerDefectsOpen,
    [Parameter(Mandatory)][int]$CriticalDefectsOpen,
    [Parameter(Mandatory)][int]$MajorDefectsOpen,
    [Parameter(Mandatory)][int]$MinorDefectsOpen,
    [Parameter(Mandatory)][string]$Source,
    [Parameter(Mandatory)][string]$AssessedBy,
    [Parameter(Mandatory)][string]$AssessmentMethod,
    [string]$ReportPath = "reports/feature-med-008-internal-test-environment-e2e-stabilization/defect-summary.md"
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
. (Join-Path $PSScriptRoot "lib\Evidence.ps1")

foreach ($pair in @(
    @{ Name = "BlockerDefectsOpen"; Value = $BlockerDefectsOpen },
    @{ Name = "CriticalDefectsOpen"; Value = $CriticalDefectsOpen },
    @{ Name = "MajorDefectsOpen"; Value = $MajorDefectsOpen },
    @{ Name = "MinorDefectsOpen"; Value = $MinorDefectsOpen }
)) {
    if ($pair.Value -lt 0) {
        throw "-$($pair.Name) must be a non-negative integer, got $($pair.Value). Defect counts are never inferred or clamped - fix the caller's input."
    }
}

if ([string]::IsNullOrWhiteSpace($Source)) {
    throw "-Source is mandatory and must describe where these defect counts came from (e.g. a specific Codex review report, or 'pre-review engineering assessment after full quality and acceptance validation'). Refusing to record an unsourced defect count."
}
if ([string]::IsNullOrWhiteSpace($AssessedBy)) {
    throw "-AssessedBy is mandatory - who/what performed this defect assessment."
}
if ([string]::IsNullOrWhiteSpace($AssessmentMethod)) {
    throw "-AssessmentMethod is mandatory - how this assessment was performed."
}

$overallResult = if ($BlockerDefectsOpen -eq 0 -and $CriticalDefectsOpen -eq 0) { "PASS" } else { "FAIL" }

$fields = [ordered]@{
    evidence_type         = "defect_summary"
    task_id               = "MED-008"
    git_commit             = Get-CurrentGitCommit -RepoRoot $repoRoot
    blocker_defects_open   = $BlockerDefectsOpen
    critical_defects_open  = $CriticalDefectsOpen
    major_defects_open     = $MajorDefectsOpen
    minor_defects_open     = $MinorDefectsOpen
    source                 = $Source
    assessed_by            = $AssessedBy
    assessment_method      = $AssessmentMethod
    overall_result         = $overallResult
    completed_at_utc       = Get-UtcTimestamp
}

$body = [System.Collections.Generic.List[string]]::new()
$body.Add("# MED-008 defect summary")
$body.Add("")
$body.Add((New-MachineReadableSummaryBlock -Fields $fields))
$body.Add("")
$body.Add("Explicit, sourced defect-count evidence - overall_result is PASS only when both blocker_defects_open and critical_defects_open are exactly 0. Never hardcoded: every count above and the source/assessed_by/assessment_method fields are mandatory parameters to this script, not defaults - no PII, no credential, no raw defect-tracker content, only counts and a provenance label.")

$reportFullPath = Join-Path $repoRoot $ReportPath
Write-EvidenceReportAtomic -Path $reportFullPath -Content ($body -join "`n")
Write-Host "Defect summary written to $ReportPath (overall_result: $overallResult)" -ForegroundColor Cyan

if ($overallResult -ne "PASS") { exit 1 }
exit 0
