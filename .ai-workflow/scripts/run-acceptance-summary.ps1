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
    [string]$ReportPath = "reports/feature-med-008-internal-test-environment-e2e-stabilization/acceptance-summary.md",
    # MED-008 repair cycle (Codex finding): defect counts are never
    # hardcoded here - they must come from an explicit, sourced evidence
    # report (see run-defect-summary.ps1), read and validated below. A
    # missing/invalid/stale defect report fails this script outright
    # rather than silently defaulting to zero.
    [string]$DefectEvidencePath = "reports/feature-med-008-internal-test-environment-e2e-stabilization/defect-summary.md",
    # -ValidateDefectProvenance: exercises Get-DefectCounts/Write-
    # InvalidatedReport against disposable temp files under the OS temp
    # directory - never this repo's own reports/. Exits without touching
    # any real evidence report.
    [switch]$ValidateDefectProvenance
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
. (Join-Path $PSScriptRoot "lib\Evidence.ps1")

function Write-InvalidatedReport {
    # Never leave a misleadingly stale (possibly PASS) report in place when
    # this script fails before it can compute a fresh, accurate result.
    param([string]$Path, [string]$Reason)
    $content = "# MED-008 acceptance summary - INVALID (generation failed)`n`nReason: $Reason`n`nThis report does not reflect a real acceptance result - a previous run's output has been invalidated rather than left in place misleadingly.`n"
    Write-EvidenceReportAtomic -Path $Path -Content $content
}

function Get-DefectCounts {
    <#
      Reads and validates blocker_defects_open/critical_defects_open/
      source/git_commit from an explicit defect-summary evidence report
      (see run-defect-summary.ps1). Throws (never returns a fabricated
      zero) if the report is missing, malformed, has a negative/non-
      integer count, an empty source, or a git_commit that does not match
      the current commit (a stale defect assessment from a prior commit
      must never certify the current one).
    #>
    param([Parameter(Mandatory)][string]$Path, [Parameter(Mandatory)][string]$CurrentCommit)

    if (-not (Test-Path $Path)) {
        throw "Defect evidence report not found at $Path. Acceptance summary generation requires an explicit, sourced defect count - run run-defect-summary.ps1 first. Refusing to default to zero."
    }
    $content = Get-Content -Raw -Encoding utf8 -Path $Path
    $match = [regex]::Match($content, '```[^\r\n]*\r?\n(?<body>.*?)\r?\n```', [System.Text.RegularExpressions.RegexOptions]::Singleline)
    if (-not $match.Success) {
        throw "Defect evidence report at $Path has no machine-readable summary block. Refusing to default to zero."
    }
    $fields = @{}
    foreach ($line in ($match.Groups["body"].Value -split "`r?`n")) {
        $parts = $line -split ":", 2
        if ($parts.Count -eq 2) { $fields[$parts[0].Trim()] = $parts[1].Trim() }
    }
    foreach ($required in @("blocker_defects_open", "critical_defects_open", "source", "git_commit")) {
        if (-not $fields.ContainsKey($required) -or [string]::IsNullOrWhiteSpace($fields[$required])) {
            throw "Defect evidence report at $Path is missing required field '$required'. Refusing to default to zero."
        }
    }
    $blocker = 0
    $critical = 0
    if (-not [int]::TryParse($fields["blocker_defects_open"], [ref]$blocker) -or $blocker -lt 0) {
        throw "Defect evidence report at $Path has an invalid blocker_defects_open value ('$($fields['blocker_defects_open'])') - must be a non-negative integer."
    }
    if (-not [int]::TryParse($fields["critical_defects_open"], [ref]$critical) -or $critical -lt 0) {
        throw "Defect evidence report at $Path has an invalid critical_defects_open value ('$($fields['critical_defects_open'])') - must be a non-negative integer."
    }
    if ($fields["git_commit"] -ne $CurrentCommit) {
        throw "Defect evidence report at $Path was generated for commit $($fields['git_commit']), which does not match the current commit $CurrentCommit. A defect assessment must be regenerated for the commit it is certifying - refusing to reuse a stale assessment."
    }
    return [PSCustomObject]@{ Blocker = $blocker; Critical = $critical; Source = $fields["source"] }
}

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

# MED-008 repair cycle (Codex finding): the SAME authoritative required-
# field list frontend/scripts/convert-playwright-json-to-evidence.ts's
# own REQUIRED_FIELDS constant defines - kept here as an independent
# second copy so acceptance-summary.md never has to trust the
# converter's overall_result alone (defense in depth). Keep in sync with
# that TS constant and .ai-workflow/scripts/run-review.ps1's own copy if
# the required field set ever changes.
$Med008RequiredPlaywrightFields = @(
    "owner_flow", "manager_flow", "operator_flow", "content_editor_flow",
    "auditor_flow", "tenant_isolation", "csrf", "session_rejection",
    "owner_patient_created", "owner_appointment_created", "owner_appointment_confirmed",
    "owner_initial_reminder_found", "owner_appointment_rescheduled",
    "owner_old_reminder_invalidated", "owner_new_reminder_materialized",
    "owner_appointment_cancelled", "owner_cancelled_reminders_inactive", "owner_flow_cleanup"
)

function Get-PlaywrightEvidenceDefenseResult {
    <#
      Independently re-derives PASS/FAIL for playwright-validation.md -
      never trusts its own overall_result field alone. Returns "FAIL" if
      the report is missing, has no machine-readable block, has any
      required field missing/not exactly PASS, or a non-zero required-
      fields-not-run/failed counter or non-empty missing/failed name
      list - "PASS" only when every one of those independently checks
      out too.
    #>
    param([string]$Path)
    if (-not (Test-Path $Path)) { return "MISSING" }
    $content = Get-Content -Raw -Encoding utf8 -Path $Path
    $match = [regex]::Match($content, '```[^\r\n]*\r?\n(?<body>.*?)\r?\n```', [System.Text.RegularExpressions.RegexOptions]::Singleline)
    if (-not $match.Success) { return "FAIL" }
    $fields = @{}
    foreach ($line in ($match.Groups["body"].Value -split "`r?`n")) {
        $parts = $line -split ":", 2
        if ($parts.Count -eq 2) { $fields[$parts[0].Trim()] = $parts[1].Trim() }
    }
    if ($fields["overall_result"] -ne "PASS") { return "FAIL" }
    # MED-008 repair cycle (Codex finding): a crashed/killed Playwright
    # invocation could otherwise leave a STALE prior-run JSON for the
    # converter to (mis)trust - independently require every one of these
    # provenance/freshness signals too, never overall_result alone.
    if (-not $fields.ContainsKey("run_id") -or [string]::IsNullOrWhiteSpace($fields["run_id"])) { return "FAIL" }
    if (-not $fields.ContainsKey("json_freshness_result") -or $fields["json_freshness_result"] -ne "PASS") { return "FAIL" }
    if (-not $fields.ContainsKey("json_parse_result") -or $fields["json_parse_result"] -ne "PASS") { return "FAIL" }
    if (-not $fields.ContainsKey("playwright_exit_code") -or $fields["playwright_exit_code"] -ne "0") { return "FAIL" }
    $interruptedValue = 0
    if (-not $fields.ContainsKey("tests_interrupted") -or -not [int]::TryParse($fields["tests_interrupted"], [ref]$interruptedValue) -or $interruptedValue -ne 0) { return "FAIL" }
    foreach ($counterField in @("required_fields_not_run", "required_fields_failed")) {
        if (-not $fields.ContainsKey($counterField)) { return "FAIL" }
        $counterValue = 0
        if (-not [int]::TryParse($fields[$counterField], [ref]$counterValue) -or $counterValue -ne 0) { return "FAIL" }
    }
    foreach ($listField in @("missing_required_fields", "failed_required_fields")) {
        if ($fields.ContainsKey($listField) -and -not [string]::IsNullOrWhiteSpace($fields[$listField])) { return "FAIL" }
    }
    foreach ($field in $Med008RequiredPlaywrightFields) {
        if (-not $fields.ContainsKey($field) -or $fields[$field] -ne "PASS") { return "FAIL" }
    }
    return "PASS"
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

function New-DefectReportBody {
    <#
      Builds a synthetic defect-summary.md machine-readable body for
      testing - never uses this repo's own reports/, only a caller-
      supplied temp path. $Overrides lets a scenario knock out or corrupt
      one field to exercise Get-DefectCounts' validation.
    #>
    param([hashtable]$Fields, [string[]]$OmitKeys = @())
    $lines = [System.Collections.Generic.List[string]]::new()
    $lines.Add('```')
    foreach ($key in $Fields.Keys) {
        if ($OmitKeys -contains $key) { continue }
        $lines.Add("${key}: $($Fields[$key])")
    }
    $lines.Add('```')
    return ($lines -join "`n")
}

function Copy-FieldsWithOverride {
    param([hashtable]$Fields, [hashtable]$Overrides)
    $copy = [ordered]@{}
    foreach ($key in $Fields.Keys) { $copy[$key] = $Fields[$key] }
    foreach ($key in $Overrides.Keys) { $copy[$key] = $Overrides[$key] }
    return $copy
}

if ($ValidateDefectProvenance) {
    $failures = [System.Collections.Generic.List[string]]::new()
    $tempDir = Join-Path ([System.IO.Path]::GetTempPath()) ("acceptance-defect-validation-" + [System.Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $tempDir | Out-Null
    $realCommit = Get-CurrentGitCommit -RepoRoot $repoRoot

    try {
        $baseFields = [ordered]@{
            evidence_type = "defect_summary"; task_id = "MED-008"; git_commit = $realCommit
            blocker_defects_open = 0; critical_defects_open = 0; major_defects_open = 0; minor_defects_open = 0
            source = "unit test fixture"; assessed_by = "test"; assessment_method = "test"; overall_result = "PASS"
        }

        # 1: missing blocker count -> fail.
        $p1 = Join-Path $tempDir "missing-blocker.md"
        Set-Content -Path $p1 -Value (New-DefectReportBody -Fields $baseFields -OmitKeys @("blocker_defects_open"))
        try { Get-DefectCounts -Path $p1 -CurrentCommit $realCommit; $failures.Add("Scenario 1: missing blocker_defects_open did not fail.") } catch {}

        # 2: missing critical count -> fail.
        $p2 = Join-Path $tempDir "missing-critical.md"
        Set-Content -Path $p2 -Value (New-DefectReportBody -Fields $baseFields -OmitKeys @("critical_defects_open"))
        try { Get-DefectCounts -Path $p2 -CurrentCommit $realCommit; $failures.Add("Scenario 2: missing critical_defects_open did not fail.") } catch {}

        # 3: missing provenance (source) -> fail.
        $p3 = Join-Path $tempDir "missing-source.md"
        Set-Content -Path $p3 -Value (New-DefectReportBody -Fields $baseFields -OmitKeys @("source"))
        try { Get-DefectCounts -Path $p3 -CurrentCommit $realCommit; $failures.Add("Scenario 3: missing source did not fail.") } catch {}

        # 4: negative blocker count -> fail.
        $negFields = Copy-FieldsWithOverride -Fields $baseFields -Overrides @{ blocker_defects_open = -1 }
        $p4 = Join-Path $tempDir "negative-blocker.md"
        Set-Content -Path $p4 -Value (New-DefectReportBody -Fields $negFields)
        try { Get-DefectCounts -Path $p4 -CurrentCommit $realCommit; $failures.Add("Scenario 4: negative blocker_defects_open did not fail.") } catch {}

        # 5: non-integer count -> fail.
        $nonIntFields = Copy-FieldsWithOverride -Fields $baseFields -Overrides @{ critical_defects_open = "many" }
        $p5 = Join-Path $tempDir "non-integer.md"
        Set-Content -Path $p5 -Value (New-DefectReportBody -Fields $nonIntFields)
        try { Get-DefectCounts -Path $p5 -CurrentCommit $realCommit; $failures.Add("Scenario 5: non-integer critical_defects_open did not fail.") } catch {}

        # 6/8: blocker > 0 prevents PASS; explicit zero counts + provenance -> PASS.
        $blockerFields = Copy-FieldsWithOverride -Fields $baseFields -Overrides @{ blocker_defects_open = 1 }
        $p6 = Join-Path $tempDir "blocker-open.md"
        Set-Content -Path $p6 -Value (New-DefectReportBody -Fields $blockerFields)
        $counts6 = Get-DefectCounts -Path $p6 -CurrentCommit $realCommit
        $overall6 = if ($counts6.Blocker -gt 0 -or $counts6.Critical -gt 0) { "FAIL" } else { "PASS" }
        if ($overall6 -ne "FAIL") { $failures.Add("Scenario 6: blocker_defects_open=1 did not force overall_result to FAIL.") }

        # 7: critical > 0 prevents PASS.
        $criticalFields = Copy-FieldsWithOverride -Fields $baseFields -Overrides @{ critical_defects_open = 2 }
        $p7 = Join-Path $tempDir "critical-open.md"
        Set-Content -Path $p7 -Value (New-DefectReportBody -Fields $criticalFields)
        $counts7 = Get-DefectCounts -Path $p7 -CurrentCommit $realCommit
        $overall7 = if ($counts7.Blocker -gt 0 -or $counts7.Critical -gt 0) { "FAIL" } else { "PASS" }
        if ($overall7 -ne "FAIL") { $failures.Add("Scenario 7: critical_defects_open=2 did not force overall_result to FAIL.") }

        # 8/9/12: explicit zero counts + provenance -> PASS, counts/source recorded exactly.
        $p8 = Join-Path $tempDir "clean.md"
        Set-Content -Path $p8 -Value (New-DefectReportBody -Fields $baseFields)
        $counts8 = Get-DefectCounts -Path $p8 -CurrentCommit $realCommit
        if ($counts8.Blocker -ne 0 -or $counts8.Critical -ne 0) { $failures.Add("Scenario 8/9: clean zero-count fixture was not read back as exactly 0/0.") }
        if ($counts8.Source -ne "unit test fixture") { $failures.Add("Scenario 12: defect source was not recorded/read back exactly.") }

        # 10: stale PASS replaced/invalidated on failure.
        $p10 = Join-Path $tempDir "acceptance-summary-stale.md"
        Set-Content -Path $p10 -Value "# MED-008 acceptance summary`n`n## Machine-readable summary`n`n``````n overall_result: PASS`n``````n"
        Write-InvalidatedReport -Path $p10 -Reason "test-forced invalidation"
        $staleContent = Get-Content -Raw -Path $p10
        if ($staleContent -match "overall_result: PASS" -or $staleContent -notmatch "INVALID") {
            $failures.Add("Scenario 10: Write-InvalidatedReport did not replace a stale PASS report with an invalidated one.")
        }

        # 11: git commit mismatch -> fail.
        $mismatchFields = Copy-FieldsWithOverride -Fields $baseFields -Overrides @{ git_commit = "0000000000000000000000000000000000000000" }
        $p11 = Join-Path $tempDir "commit-mismatch.md"
        Set-Content -Path $p11 -Value (New-DefectReportBody -Fields $mismatchFields)
        try { Get-DefectCounts -Path $p11 -CurrentCommit $realCommit; $failures.Add("Scenario 11: git_commit mismatch did not fail.") } catch {}

        # 13: acceptance summary machine-readable block includes defect provenance field.
        $selfSourceText = Get-Content -Raw -Encoding utf8 -LiteralPath $PSCommandPath
        if ($selfSourceText -notmatch "defect_counts_source\s*=") {
            $failures.Add("Scenario 13: acceptance-summary field set no longer includes defect_counts_source.")
        }

        # 14: no hardcoded defect-zero literals remain in the generator logic
        # (the specific pattern this whole repair cycle exists to remove).
        if ($selfSourceText -match '\$blockerDefectsOpen\s*=\s*0\b' -or $selfSourceText -match '\$criticalDefectsOpen\s*=\s*0\b') {
            $failures.Add("Scenario 14: a hardcoded '= 0' literal assignment to the blocker/critical defect count variables still exists in the generator.")
        }
    } finally {
        Remove-Item -Recurse -Force $tempDir -ErrorAction SilentlyContinue
    }

    if ($failures.Count -gt 0) {
        Write-Host "Defect-provenance validation FAILED:"
        foreach ($f in $failures) { Write-Host "  - $f" }
        exit 1
    }
    Write-Host "Defect-provenance validation PASSED (14 scenarios, disposable temp dir, now removed)."
    exit 0
}

$evidenceDir = "reports\feature-med-008-internal-test-environment-e2e-stabilization"
$smokeResult = Get-OverallResult -Path (Join-Path $repoRoot "$evidenceDir\smoke-validation.md")
# Never trusts playwright-validation.md's own overall_result alone (MED-008
# repair cycle, Codex finding) - Get-PlaywrightEvidenceDefenseResult
# independently re-derives PASS/FAIL from every required field.
$playwrightResult = Get-PlaywrightEvidenceDefenseResult -Path (Join-Path $repoRoot "$evidenceDir\playwright-validation.md")
$backupRestoreResult = Get-OverallResult -Path (Join-Path $repoRoot "$evidenceDir\backup-restore-validation.md")
$runtimeResult = Get-OverallResult -Path (Join-Path $repoRoot "$evidenceDir\runtime-validation.md")
$migrationResult = Get-MigrationOverallResult -Path (Join-Path $repoRoot "reports\migration-validation-latest.md")
$qualityGatesResult = Get-OverallResult -Path (Join-Path $repoRoot "reports\quality-gates-latest.md")
$restartPersistenceResult = if ((Test-Path (Join-Path $repoRoot "$evidenceDir\runtime-validation.md"))) {
    $rtContent = Get-Content -Raw -Encoding utf8 -Path (Join-Path $repoRoot "$evidenceDir\runtime-validation.md")
    if ($rtContent -match "persistence_verified:\s*true") { "PASS" } else { "FAIL" }
} else { "MISSING" }

$currentCommit = Get-CurrentGitCommit -RepoRoot $repoRoot
$reportFullPath = Join-Path $repoRoot $ReportPath
$defectEvidenceFullPath = Join-Path $repoRoot $DefectEvidencePath

# Explicit, sourced defect counts (MED-008 repair cycle, Codex finding) -
# never a hardcoded zero. A missing/invalid/stale defect report is a hard
# failure here: any pre-existing acceptance-summary.md at $ReportPath is
# invalidated (overwritten with a non-PASS marker, never left as a stale
# PASS) rather than silently surviving untouched.
try {
    $defectCounts = Get-DefectCounts -Path $defectEvidenceFullPath -CurrentCommit $currentCommit
} catch {
    Write-InvalidatedReport -Path $reportFullPath -Reason $_.Exception.Message
    Write-Error $_.Exception.Message
    exit 1
}
$blockerDefectsOpen = $defectCounts.Blocker
$criticalDefectsOpen = $defectCounts.Critical
$defectCountsSource = $defectCounts.Source

$allResults = @($smokeResult, $playwrightResult, $backupRestoreResult, $runtimeResult, $migrationResult, $qualityGatesResult, $restartPersistenceResult)
$overallResult = if (($allResults | Where-Object { $_ -ne "PASS" }) -or $blockerDefectsOpen -gt 0 -or $criticalDefectsOpen -gt 0) { "FAIL" } else { "PASS" }

$fields = [ordered]@{
    task_id                       = "MED-008"
    git_commit                    = $currentCommit
    smoke_result                  = $smokeResult
    playwright_result             = $playwrightResult
    backup_restore_result         = $backupRestoreResult
    runtime_result                = $runtimeResult
    restart_persistence_result    = $restartPersistenceResult
    migration_validation_result   = $migrationResult
    quality_gates_result          = $qualityGatesResult
    blocker_defects_open          = $blockerDefectsOpen
    critical_defects_open         = $criticalDefectsOpen
    defect_counts_source          = $defectCountsSource
    overall_result                = $overallResult
    completed_at_utc              = Get-UtcTimestamp
}

$body = [System.Collections.Generic.List[string]]::new()
$body.Add("# MED-008 acceptance summary")
$body.Add("")
$body.Add((New-MachineReadableSummaryBlock -Fields $fields))
$body.Add("")
$body.Add("Aggregates reports/feature-med-008-internal-test-environment-e2e-stabilization/{smoke,playwright,backup-restore,runtime}-validation.md plus reports/migration-validation-latest.md and reports/quality-gates-latest.md - a MISSING value means the underlying report has not been generated yet for this commit, and is treated as a failure, never silently skipped. Defect counts are read from $DefectEvidencePath (see run-defect-summary.ps1) - never hardcoded here.")

Write-EvidenceReportAtomic -Path $reportFullPath -Content ($body -join "`n")
Write-Host "Acceptance summary written to $ReportPath" -ForegroundColor Cyan

if ($overallResult -ne "PASS") { exit 1 }
exit 0
