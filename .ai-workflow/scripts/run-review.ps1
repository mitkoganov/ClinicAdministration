# AI: Review Current Changes
# Runs Codex CLI as an independent reviewer over a self-contained review
# packet - not by letting Codex run its own shell/filesystem tool calls.
#
# Why: Codex's own read-only-sandbox shell tool fails outright on this
# machine (`windows sandbox: CreateProcessWithLogonW failed: 267`), so any
# review that depends on Codex calling `git diff`, `Get-Content`, etc. from
# inside its sandbox produces no review at all (exit 0, but the model
# explicitly reports it couldn't inspect anything). Instead, this script
# collects every input Codex needs - governing docs, task, git status/diff,
# untracked file contents, quality-gate output - into one packet, and
# instructs Codex not to attempt any tool call at all.
#
# The prompt+packet is piped to Codex via stdin (a file, redirected), never
# as a command-line argument - a multiline string handed to -ArgumentList
# can be re-split on whitespace/newlines before the target process sees it.
# See Invoke-CapturedCommand's -StandardInputPath in common.ps1.
#
# Diff baseline: the tracked-file diff/status/name-list always compares
# against an explicit commit - `HEAD` while there is uncommitted work, or
# the merge-base commit on a clean tree - never the bare working-tree-vs-
# index comparison a plain `git diff`/`git diff --name-only` performs. The
# bare form only sees UNSTAGED changes, so a partially staged tree (stage
# file A, leave file B unstaged) silently dropped file A from the packet.
# `git diff HEAD`/`git diff --name-status HEAD` inherently reflect the full
# working-tree state (index + worktree combined) relative to one baseline,
# so a file with both staged and unstaged edits is represented exactly
# once, with its final on-disk content and one combined diff - never two
# separately-collected layers that could double-count or disagree.
#
# -DryRun builds and saves the prompt + packet files (for inspection) and
# stops before invoking Codex at all - use this to check what would be sent
# without spending a Codex call.
#
# -ValidateProvenance builds the packet (like -DryRun) and then asserts the
# embedded-evidence/omitted-files provenance rules hold - no report file is
# ever both embedded as evidence and listed as omitted, generic reports/
# noise and this tooling's own self-referential output stay excluded, and
# the two allowlisted evidence files are embedded whenever present. Exits
# non-zero without invoking Codex if any assertion fails.
#
# -ValidateDiffCollection builds several packets against a disposable,
# throwaway Git repository under the OS temp directory (never this
# repository) covering staged-only/unstaged-only/mixed/added/deleted/
# renamed/untracked/report-noise/clean-tree/incremental-baseline scenarios,
# and asserts the packet-construction logic (the same Build-ReviewPacket
# function a real review uses - not a re-implemented approximation)
# handles every one of them correctly with no duplicate entries and no
# mutation of the disposable repo's own Git index. Exits non-zero without
# invoking Codex if any assertion fails.
#
# -Incremental (with -BaselineCommit, optionally -ToCommit) reviews only
# the commits after a chosen, already-reviewed baseline, instead of the
# full merge-base-with-master diff every -FullBranch (default) run
# re-embeds. Root cause this exists to fix: on a long-running repair
# branch, that full-branch diff keeps growing every round, and pinning
# individual files to survive the size budget just moves the omission to
# a DIFFERENT unpinned file next round (see MED-004's repair history) -
# the size budget itself was never the real problem, re-reviewing the
# entire branch from scratch every round was. Incremental mode instead:
#   - diffs from $BaselineCommit to the current tree (a single git ref,
#     not a range, so uncommitted staged/unstaged work on top of HEAD is
#     still included - exactly how -FullBranch's "uncommitted" mode
#     already diffs against a single ref, just pointed at the baseline
#     instead of HEAD);
#   - marks EVERY file touched by that diff as Tier 1 (never droppable),
#     not just a hand-maintained hint list - the omission this whole
#     mode exists to prevent can no longer recur for anything actually
#     reviewed;
#   - adds a fixed, documented auth-context allowlist (session/CSRF/auth
#     service/user-account files - see $authContextAllowlist below) as
#     Tier 2 (droppable only if the packet cannot otherwise fit, never
#     silently, since Incremental's drop threshold only removes Tier 3);
#   - adds compact, Git-derived baseline evidence (commit list, blob
#     hashes, prior repair commit messages) instead of re-embedding full
#     file contents for anything already covered by the baseline;
#   - hard-fails packet generation (never produces an incomplete packet)
#     if the baseline is not an ancestor of the target commit, if the
#     target commit does not match actual HEAD, or if any file the
#     incremental diff touched is missing a Tier 0/1 section afterward.
# -ExcludeContextManifest (default off, i.e. the manifest is included by
# default) drops the compact Tier 2 baseline-evidence/frontend-unchanged-
# evidence sections, keeping Tier 0/1 only, for a smaller diagnostic
# packet.
#
# -IncludeVerboseEvidence (default off): the two allowlisted evidence
# reports (reports/quality-gates-latest.md, reports/migration-validation-
# latest.md) are embedded as a COMPACT, deterministically-extracted
# summary by default (see Get-CompactEvidence below) - full verbatim
# embedding (the old, default-on behavior) is what grew an Incremental
# packet past budget on a long-running branch: these reports accumulate
# verbose Docker build logs, package-download output, and repeated
# command transcripts round after round, none of which a reviewer needs
# to verify "did the gates pass" - only the PASS/FAIL per gate and the
# test counts do. Pass this switch to fall back to full verbatim
# embedding for debugging the extraction itself. Compact evidence is
# still Tier 1 (never dropped) and still goes through the same
# $EvidenceAllowlist/Add-EvidenceSection path as before - only the
# CONTENT embedded for those two paths changed, not their tier or
# allowlist status.
#
# -ValidateCompactEvidence: builds several compact-evidence extractions
# against disposable temporary report files (never this repo's own
# reports/) covering a passing report, a report with a failed gate, a
# report missing its machine-readable summary block, and a migration
# report with a failed step - asserts Get-CompactEvidence extracts the
# right fields, hard-fails (throws) on a missing marker or a non-PASS
# result, never embeds the raw verbose body, and produces a summary far
# smaller than the raw input. Exits non-zero without invoking Codex if
# any assertion fails.
#
# Official MED-008 review workflow (Codex repair finding: the evidence-
# freshness gate trusted a report's own recorded git_commit == HEAD even
# when the reviewed tree also included staged/unstaged changes on top of
# HEAD) - a real (non -DryRun/-ValidateProvenance) MED-008 review now
# REQUIRES a clean source tree first, or it refuses outright before any
# packet is built or Codex is invoked (see Get-Med008DirtySourcePaths):
#   1. commit every source/config/doc/test/migration change - the only
#      paths allowed to stay dirty are under reports/, and even a
#      STAGED reports/ path is refused (reports/ must never be staged
#      or committed at all);
#   2. regenerate every MED-008 evidence report against the exact new
#      HEAD;
#   3. run this script in Incremental/official mode.
# `git add reports/...` is never the fix for a refusal here - reports/
# being dirty is fine; anything ELSE being dirty is the problem.

param(
    [switch]$DryRun, [switch]$ValidateProvenance, [switch]$ValidateDiffCollection,
    [switch]$Incremental, [string]$BaselineCommit, [string]$ToCommit,
    [switch]$ExcludeContextManifest, [switch]$IncludeVerboseEvidence,
    [switch]$ValidateCompactEvidence, [string]$TaskId
)

. "$PSScriptRoot\common.ps1"

$root = Get-RepoRoot
$fence = [string]::new('`', 3)

# ---------------------------------------------------------------------------
# Task-scoped evidence gating (MED-008 repair cycle finding: the MED-008
# evidence-completeness gate previously ran unconditionally for every review,
# regardless of which task the branch/commit under review actually belongs
# to - blocking any future non-MED-008 review with irrelevant requirements).
#
# Resolution precedence (first match wins - never inferred from anything
# fragile like packet text mentioning "MED-008", a reports/ directory merely
# existing, commit history, or a stale reports file being present):
#   1. An explicit -TaskId parameter.
#   2. The structured "## 1. Task ID" value in tasks/current/task.md.
#   3. An exact branch-name prefix match (feature/med-###-...).
#   4. A safe generic fallback - no task ID, gate disabled.
#
# An explicit -TaskId that disagrees with tasks/current/task.md's own Task ID
# is a conflict and fails safely (throws) rather than silently picking one.
# ---------------------------------------------------------------------------
# MED-008 repair cycle (Codex finding): the SAME authoritative required-
# field list frontend/scripts/convert-playwright-json-to-evidence.ts's
# own REQUIRED_FIELDS constant defines - kept here as a second,
# independent copy specifically so this review gate never has to TRUST
# the converter's own overall_result alone (defense in depth: if the
# converter itself ever regresses, this gate still catches it). If the
# TS constant's field list ever changes, this list must be updated to
# match - never silently drift apart.
$Med008RequiredPlaywrightFields = @(
    "owner_flow", "manager_flow", "operator_flow", "content_editor_flow",
    "auditor_flow", "tenant_isolation", "csrf", "session_rejection",
    "owner_patient_created", "owner_appointment_created", "owner_appointment_confirmed",
    "owner_initial_reminder_found", "owner_appointment_rescheduled",
    "owner_old_reminder_invalidated", "owner_new_reminder_materialized",
    "owner_appointment_cancelled", "owner_cancelled_reminders_inactive", "owner_flow_cleanup"
)

function Get-Med008PlaywrightEvidenceFailures {
    <#
      Defense-in-depth validation of playwright-validation.md specifically
      (MED-008 repair cycle, Codex finding: overall_result alone was not
      trustworthy - a focused/partial Playwright run could report PASS).
      Never relies on overall_result by itself - independently checks the
      aggregate required-field counters AND every individual mandatory
      field name, so a regression in EITHER the converter's aggregate
      math OR a single field's value is caught here too.
    #>
    param([Parameter(Mandatory)][hashtable]$ReportFields, [Parameter(Mandatory)][string]$RelReportPath)

    $failures = [System.Collections.Generic.List[string]]::new()

    # MED-008 repair cycle (Codex finding): a crashed/killed Playwright
    # invocation could otherwise leave a STALE prior-run JSON for the
    # converter to (mis)trust - never rely on the converter's own
    # overall_result alone to catch this; independently require every
    # one of these provenance/freshness signals here too.
    if (-not $ReportFields.ContainsKey("run_id") -or [string]::IsNullOrWhiteSpace($ReportFields["run_id"])) {
        $failures.Add("$RelReportPath is missing a non-empty 'run_id' - cannot verify this evidence came from a specific, identifiable Playwright invocation.")
    }
    if (-not $ReportFields.ContainsKey("json_freshness_result") -or $ReportFields["json_freshness_result"] -ne "PASS") {
        $failures.Add("$RelReportPath has json_freshness_result = '$($ReportFields['json_freshness_result'])', not PASS - the underlying Playwright JSON may be missing, empty, or stale from a prior run.")
    }
    if (-not $ReportFields.ContainsKey("json_parse_result") -or $ReportFields["json_parse_result"] -ne "PASS") {
        $failures.Add("$RelReportPath has json_parse_result = '$($ReportFields['json_parse_result'])', not PASS - the underlying Playwright JSON could not be parsed.")
    }
    if (-not $ReportFields.ContainsKey("playwright_exit_code") -or $ReportFields["playwright_exit_code"] -ne "0") {
        $failures.Add("$RelReportPath has playwright_exit_code = '$($ReportFields['playwright_exit_code'])', not 0 - the Playwright process itself did not exit cleanly.")
    }
    $interruptedValue = 0
    if (-not $ReportFields.ContainsKey("tests_interrupted") -or -not [int]::TryParse($ReportFields["tests_interrupted"], [ref]$interruptedValue) -or $interruptedValue -ne 0) {
        $failures.Add("$RelReportPath has tests_interrupted = '$($ReportFields['tests_interrupted'])', not 0 - an interrupted/aborted test can never certify MED-008 acceptance.")
    }

    foreach ($counterField in @("required_fields_not_run", "required_fields_failed")) {
        if (-not $ReportFields.ContainsKey($counterField)) {
            $failures.Add("$RelReportPath is missing the '$counterField' field - cannot independently verify Playwright evidence completeness.")
            continue
        }
        $counterValue = 0
        if (-not [int]::TryParse($ReportFields[$counterField], [ref]$counterValue) -or $counterValue -ne 0) {
            $failures.Add("$RelReportPath has $counterField = '$($ReportFields[$counterField])', not 0 - the Playwright suite did not fully and successfully cover every required MED-008 scenario.")
        }
    }
    foreach ($listField in @("missing_required_fields", "failed_required_fields")) {
        if ($ReportFields.ContainsKey($listField) -and -not [string]::IsNullOrWhiteSpace($ReportFields[$listField])) {
            $failures.Add("$RelReportPath reports non-empty $listField = '$($ReportFields[$listField])'.")
        }
    }
    foreach ($field in $Med008RequiredPlaywrightFields) {
        if (-not $ReportFields.ContainsKey($field)) {
            $failures.Add("$RelReportPath is missing required Playwright evidence field '$field'.")
            continue
        }
        if ($ReportFields[$field] -ne "PASS") {
            $failures.Add("$RelReportPath has required field '$field' = '$($ReportFields[$field])', not PASS.")
        }
    }
    return $failures
}

function Get-Med008EvidenceGateFailures {
    <#
      The MED-008 evidence-completeness requirement set, factored out so the
      real preflight gate (main script body, below) and -ValidateDiffCollection
      scenarios exercise the exact same logic rather than two copies that can
      drift apart.
    #>
    param(
        [Parameter(Mandatory)][string]$RepoRoot,
        [Parameter(Mandatory)][string]$EffectiveTargetCommit
    )
    $requiredReports = @(
        "reports\feature-med-008-internal-test-environment-e2e-stabilization\smoke-validation.md",
        "reports\feature-med-008-internal-test-environment-e2e-stabilization\playwright-validation.md",
        "reports\feature-med-008-internal-test-environment-e2e-stabilization\backup-restore-validation.md",
        "reports\feature-med-008-internal-test-environment-e2e-stabilization\runtime-validation.md",
        "reports\feature-med-008-internal-test-environment-e2e-stabilization\acceptance-summary.md"
    )
    $playwrightReportRelPath = "reports\feature-med-008-internal-test-environment-e2e-stabilization\playwright-validation.md"
    $failures = [System.Collections.Generic.List[string]]::new()
    foreach ($relReportPath in $requiredReports) {
        $fullReportPath = Join-Path $RepoRoot $relReportPath
        if (-not (Test-Path $fullReportPath)) {
            $failures.Add("$relReportPath does not exist - generate it first (see docs/internal-testing.md).")
            continue
        }
        $reportContent = Get-Content -Raw -Encoding utf8 -Path $fullReportPath
        $reportFields = Get-MachineReadableSummaryBlock -RawContent $reportContent
        if ($null -eq $reportFields) {
            $failures.Add("$relReportPath has no '## Machine-readable summary' block.")
            continue
        }
        if ($reportFields["overall_result"] -ne "PASS") {
            $failures.Add("$relReportPath has overall_result '$($reportFields['overall_result'])', not PASS.")
            continue
        }
        if ($reportFields.ContainsKey("git_commit") -and $reportFields["git_commit"] -ne $EffectiveTargetCommit) {
            $failures.Add("$relReportPath is stale: git_commit '$($reportFields['git_commit'])' does not match the current review target '$EffectiveTargetCommit'.")
        }
        if ($relReportPath -eq $playwrightReportRelPath) {
            $playwrightDefenseFailures = @(Get-Med008PlaywrightEvidenceFailures -ReportFields $reportFields -RelReportPath $relReportPath)
            foreach ($pf in $playwrightDefenseFailures) { $failures.Add($pf) }
        }
    }
    return $failures
}

function Resolve-TaskContext {
    param(
        [Parameter(Mandatory)][string]$RepoRoot,
        [string]$ExplicitTaskId
    )

    $branch = ((& git -C $RepoRoot rev-parse --abbrev-ref HEAD) | Out-String).Trim()

    $taskMdId = $null
    $taskMdPath = Join-Path $RepoRoot "tasks\current\task.md"
    if (Test-Path $taskMdPath) {
        $taskMdContent = Get-Content -Raw -Encoding utf8 -Path $taskMdPath
        if ($taskMdContent -match '(?s)##\s*1\.\s*Task ID(.*?)##\s*2\.' -and $Matches[1] -match '(MED-\d+)') {
            $taskMdId = $Matches[1].ToUpperInvariant()
        }
    }

    $branchTaskId = $null
    if ($branch -match '^feature/(med-\d+)-') {
        $branchTaskId = $Matches[1].ToUpperInvariant()
    }

    $normalizedExplicit = $null
    if (-not [string]::IsNullOrWhiteSpace($ExplicitTaskId)) {
        $normalizedExplicit = $ExplicitTaskId.Trim().ToUpperInvariant()
    }

    if ($normalizedExplicit -and $taskMdId -and $normalizedExplicit -ne $taskMdId) {
        throw "Task ID conflict: explicit -TaskId '$normalizedExplicit' does not match tasks/current/task.md's Task ID '$taskMdId'. Refusing to guess which one governs this review - pass the correct -TaskId, or update task.md, then re-run."
    }

    $resolvedTaskId = $null
    $source = "generic-fallback"
    if ($normalizedExplicit) {
        $resolvedTaskId = $normalizedExplicit
        $source = "explicit-parameter"
    } elseif ($taskMdId) {
        $resolvedTaskId = $taskMdId
        $source = "tasks/current/task.md"
    } elseif ($branchTaskId) {
        $resolvedTaskId = $branchTaskId
        $source = "branch-name-prefix"
    }

    return @{
        ResolvedTaskId  = $resolvedTaskId
        DetectionSource = $source
        GateEnabled     = ($resolvedTaskId -eq "MED-008")
        Branch          = $branch
    }
}

function Get-Med008DirtySourcePaths {
    <#
      MED-008 repair cycle (Codex finding): the evidence-freshness gate
      (Get-Med008EvidenceGateFailures, above) compares a report's own
      recorded `git_commit` against HEAD - but Incremental/uncommitted
      review mode explicitly reviews HEAD PLUS any staged/unstaged
      working-tree changes on top of it. A dirty tree can therefore
      present PASS evidence that was genuinely generated for HEAD while
      the packet actually reviews different, unvalidated code.

      For an official MED-008 review, this closes that gap the other
      direction: refuse the review outright unless the ONLY dirty paths
      are under reports/ (a generated, deliberately-never-committed
      evidence directory). Checks THREE independent sources, never just
      one - `git diff` alone would miss staged changes, and neither
      `git diff` nor `git diff --cached` reports untracked files:

        - staged changes (`git diff --cached --name-status`) - ANY
          staged path is a violation, INCLUDING one under reports/ (see
          "Reports allowance" in docs/internal-testing.md - reports/
          must never be staged/committed at all, so a staged reports/
          file is itself a policy violation, not merely a stale one);
        - unstaged tracked changes (`git diff --name-status`) - a
          violation unless the path is under reports/;
        - untracked files (`git status --porcelain` `??` entries) - a
          violation unless the path is under reports/.

      Returns a list of violation objects (Path, Status, Staged,
      Unstaged, Untracked, Reason) - deliberately no diff/file content,
      only paths and status codes, so a preflight failure message is
      always safe to print in full.
    #>
    param([Parameter(Mandatory)][string]$RepoRoot)

    $violations = [System.Collections.Generic.List[object]]::new()

    function Test-UnderReportsDir {
        param([string]$RelPath)
        $normalized = $RelPath -replace '\\', '/'
        return $normalized -eq "reports" -or $normalized.StartsWith("reports/")
    }

    $stagedLines = @(& git -C $RepoRoot diff --cached --name-status)
    foreach ($line in $stagedLines) {
        if ([string]::IsNullOrWhiteSpace($line)) { continue }
        $fields = $line -split "`t"
        $statusCode = $fields[0]
        $path = if ($statusCode.StartsWith("R") -or $statusCode.StartsWith("C")) { $fields[2] } else { $fields[1] }
        $violations.Add([PSCustomObject]@{
            Path = ($path -replace '\\', '/'); Status = $statusCode
            Staged = $true; Unstaged = $false; Untracked = $false
            Reason = "staged change - reports/ must never be staged/committed, and no other path may be staged for an official MED-008 review"
        })
    }

    $unstagedLines = @(& git -C $RepoRoot diff --name-status)
    foreach ($line in $unstagedLines) {
        if ([string]::IsNullOrWhiteSpace($line)) { continue }
        $fields = $line -split "`t"
        $statusCode = $fields[0]
        $path = if ($statusCode.StartsWith("R") -or $statusCode.StartsWith("C")) { $fields[2] } else { $fields[1] }
        $relNorm = $path -replace '\\', '/'
        if (Test-UnderReportsDir -RelPath $relNorm) { continue }
        $violations.Add([PSCustomObject]@{
            Path = $relNorm; Status = $statusCode
            Staged = $false; Unstaged = $true; Untracked = $false
            Reason = "unstaged source/config/doc/test change outside reports/ - commit it first, then regenerate evidence for the new HEAD before reviewing"
        })
    }

    $statusLines = @(& git -C $RepoRoot status --porcelain=v1)
    foreach ($line in $statusLines) {
        if ([string]::IsNullOrWhiteSpace($line)) { continue }
        if (-not $line.StartsWith("??")) { continue }
        $path = $line.Substring(3).Trim().Trim('"')
        $relNorm = $path -replace '\\', '/'
        if (Test-UnderReportsDir -RelPath $relNorm) { continue }
        $violations.Add([PSCustomObject]@{
            Path = $relNorm; Status = "??"
            Staged = $false; Unstaged = $false; Untracked = $true
            Reason = "untracked source file outside reports/ - an official MED-008 review requires a clean source tree"
        })
    }

    return $violations
}

function Get-SafeFence {
    # MED-008 repair cycle (Codex tooling finding): a fixed 3-backtick
    # fence closes early if $Content itself contains a triple-backtick
    # run (e.g. docs/internal-testing.md's own shell-command examples),
    # silently truncating the rest with no error or omission entry.
    # Returns a fence one char longer than the longest backtick run in
    # $Content (markdown rule: closing fence must be >= opening length),
    # or plain 3 backticks when none are present - unchanged for every
    # other file.
    param([string]$Content)
    $longest = 0
    foreach ($m in [regex]::Matches($Content, '`+')) {
        if ($m.Value.Length -gt $longest) { $longest = $m.Value.Length }
    }
    return [string]::new('`', [Math]::Max(3, $longest + 1))
}

# ===========================================================================
# Compact evidence extraction (see -IncludeVerboseEvidence above for why).
# Deterministic: every field comes from parsing the raw report's own
# "## Machine-readable summary" fenced key:value block (written by
# run-tests.ps1 for reports/quality-gates-latest.md, and hand-maintained
# for reports/migration-validation-latest.md, which has no separate
# generator script) plus a SHA-256 hash of the complete raw file - never a
# freely-invented summary. Throws (hard fail, never a partially-built
# packet) if the marker block is missing, if a required key is absent, or
# if the extracted overall/step result is not PASS - a compact summary
# must never be able to claim PASS when the raw report does not actually
# show it.
# ===========================================================================
function Get-Sha256Hex {
    param([string]$Content)
    $sha256 = [System.Security.Cryptography.SHA256]::Create()
    try {
        $bytes = [System.Text.Encoding]::UTF8.GetBytes($Content)
        $hash = $sha256.ComputeHash($bytes)
        return -join ($hash | ForEach-Object { $_.ToString("x2") })
    } finally {
        $sha256.Dispose()
    }
}

function Get-MachineReadableSummaryBlock {
    # Extracts the key:value lines inside the FIRST fenced block that
    # immediately follows a "## Machine-readable summary" heading. Returns
    # $null (never a partial/best-guess hashtable) if the heading or its
    # fence is not found, so callers can hard-fail deterministically.
    param([string]$RawContent)
    $match = [regex]::Match(
        $RawContent,
        '##\s*Machine-readable summary\s*\r?\n\r?\n```[^\r\n]*\r?\n(?<body>.*?)\r?\n```',
        [System.Text.RegularExpressions.RegexOptions]::Singleline
    )
    if (-not $match.Success) { return $null }
    $fields = @{}
    foreach ($line in ($match.Groups["body"].Value -split "`r?`n")) {
        if ([string]::IsNullOrWhiteSpace($line)) { continue }
        $parts = $line -split ":", 2
        if ($parts.Count -eq 2) { $fields[$parts[0].Trim()] = $parts[1].Trim() }
    }
    return $fields
}

function Get-CompactEvidence {
    # $RequiredKeys: keys that MUST be present (hard fail otherwise).
    # $PassKeys: keys whose value must literally be "PASS" (hard fail on
    # any other value, including "FAIL" or "unknown") for this evidence to
    # be usable at all - the whole point is a compact summary can never
    # assert something the raw report doesn't actually show.
    param(
        [Parameter(Mandatory)][string]$RawContent,
        [Parameter(Mandatory)][string]$RelPath,
        [string[]]$RequiredKeys,
        [string[]]$PassKeys
    )
    $hash = Get-Sha256Hex -Content $RawContent
    $rawChars = $RawContent.Length
    $fields = Get-MachineReadableSummaryBlock -RawContent $RawContent
    if ($null -eq $fields) {
        throw "Compact evidence extraction FAILED for '$RelPath': no '## Machine-readable summary' fenced block found. Regenerate this report (it must include that section) before running the review."
    }
    foreach ($key in $RequiredKeys) {
        if (-not $fields.ContainsKey($key)) {
            throw "Compact evidence extraction FAILED for '$RelPath': required key '$key' is missing from its machine-readable summary block."
        }
    }
    foreach ($key in $PassKeys) {
        if ($fields[$key] -ne "PASS") {
            throw "Compact evidence extraction FAILED for '$RelPath': '$key' is '$($fields[$key])', not PASS. A failed/incomplete evidence report can never be presented to Codex as passing - fix the underlying failure and regenerate the report first."
        }
    }
    $summaryLines = [System.Collections.Generic.List[string]]::new()
    $summaryLines.Add("Evidence mode: compact (deterministically extracted from the raw report's own machine-readable summary block - see -IncludeVerboseEvidence to embed the full raw report instead).")
    $summaryLines.Add("Raw report path: $RelPath")
    $summaryLines.Add("Raw report SHA-256: $hash")
    $summaryLines.Add("Raw report size: $rawChars characters")
    foreach ($key in ($fields.Keys | Sort-Object)) {
        $summaryLines.Add("${key}: $($fields[$key])")
    }
    $compactContent = $summaryLines -join "`n"
    return @{
        Hash = $hash
        RawChars = $rawChars
        CompactChars = $compactContent.Length
        Fields = $fields
        CompactContent = $compactContent
    }
}

# Fixed, explicit allowlist - never a pattern/wildcard - of the only
# reports/ files ever permitted to be embedded as evidence despite the
# general reports/ exclusion. Adding a new evidence file requires editing
# this list AND adding its own Add-EvidenceSection call site, so arbitrary
# files under reports/ can never bypass exclusion implicitly.
$EvidenceAllowlist = @(
    "reports/quality-gates-latest.md",
    "reports/migration-validation-latest.md",
    "reports/feature-med-008-internal-test-environment-e2e-stabilization/smoke-validation.md",
    "reports/feature-med-008-internal-test-environment-e2e-stabilization/playwright-validation.md",
    "reports/feature-med-008-internal-test-environment-e2e-stabilization/backup-restore-validation.md",
    "reports/feature-med-008-internal-test-environment-e2e-stabilization/runtime-validation.md",
    "reports/feature-med-008-internal-test-environment-e2e-stabilization/acceptance-summary.md"
)

$governingDocs = @("AGENTS.md", "CLAUDE.md", "ARCHITECTURE.md", "SECURITY.md", "tasks\current\task.md")

# Files that are excluded from the generic reports/ collection pass but are
# EXPLICITLY, individually allowlisted to be embedded as review evidence
# anyway (see Add-EvidenceSection). A file appearing here must never also
# appear in the final omitted list - that self-contradiction is exactly
# what the dedup pass inside Build-ReviewPacket prevents.
$securityCriticalHints = @(
    "core/identity.py", "core/authorization.py", "core/tenant_context.py",
    "core/config.py", "core/errors.py", "core/background_context.py", "core/audit.py"
)

# The auth API integration-test suite (split from a single large
# test_auth_api.py specifically because that file, at ~1200 lines, was
# large enough to be dropped by the size-budget logic below - see
# Build-ReviewPacket's droppable-sections pass). These are the primary
# end-to-end evidence for MED-004 auth behavior (login/logout, cookies,
# CSRF, clinic selection, stale-session handling); Codex has twice
# reported REVIEW_INCOMPLETE when this coverage was silently omitted, so
# every file here is pinned to Tier 1 (never dropped) rather than left to
# compete with other Tier 3 sections on size.
$authTestCoverageHints = @(
    "tests/integration/test_auth_login_logout_api.py",
    "tests/integration/test_auth_session_api.py",
    "tests/integration/test_auth_tenant_route_stale_cookie_api.py",
    "tests/integration/test_auth_clinic_selection_api.py",
    "tests/integration/test_auth_csrf_api.py",
    "tests/integration/test_auth_password_change_api.py",
    "tests/integration/test_auth_password_reset_api.py",
    "tests/integration/test_auth_invitation_api.py",
    "tests/integration/test_auth_dev_identity_api.py",
    "tests/integration/auth_api_helpers.py",
    "tests/integration/conftest.py",
    "tests/integration/test_password_reset_service.py",
    "tests/integration/test_session_service.py",
    "tests/integration/test_invitation_service.py",
    "tests/integration/test_auth_service.py",
    "tests/conftest.py"
)

# Incremental mode's fixed auth context profile (see this script's header
# comment on -Incremental): the minimum set of files Codex needs to
# understand ANY auth/session/CSRF/password repair, regardless of whether
# the current incremental diff happens to touch them. Embedded as Tier 2
# context (see $authContextAllowlist below) ONLY when not already covered
# by the current diff's own Tier 1 sections - this is deliberately a flat,
# explicit list, not a dependency-graph walk: this task's own instructions
# call for "minimally надеждния auth context profile", not a general
# dependency parser. Extend this list (or add a sibling profile, e.g. a
# tenancy or appointments context) if a future incremental review needs a
# different fixed context set.
$authContextAllowlist = @(
    "backend/app/core/session_dependency.py",
    "backend/app/services/session_service.py",
    "backend/app/core/csrf.py",
    "backend/app/core/errors.py",
    "backend/app/core/session_cookies.py",
    "backend/app/core/tenant_context.py",
    "backend/app/services/auth_service.py",
    "backend/app/repositories/user_account.py",
    "backend/app/models/user_account.py",
    "backend/app/core/passwords.py",
    "backend/app/api/auth.py",
    "backend/tests/integration/auth_api_helpers.py",
    "backend/tests/integration/conftest.py",
    "backend/tests/conftest.py"
)

# Top-level directories whose untracked/changed files are always candidates
# for full-content review. `docs` and `scripts` added (MED-008 repair
# cycle, Codex tooling finding): this allowlist pre-dated both
# directories, so their files were silently omitted - not a Tier/budget
# decision, a stale list. `scripts/` in particular holds this repair's own
# credential-scanner evidence file.
$includedTopLevelDirs = @("backend", "frontend", ".ai-workflow", ".vscode", "docs", "scripts")
# `reports/` is excluded from this generic loop on purpose: it holds
# generated output (including this very script's own packet/prompt/raw/
# stderr/JSON/review-latest.md) which must never recursively include
# itself. The two report files that ARE genuine review evidence
# (quality-gates-latest.md, migration-validation-latest.md) get their own
# dedicated sections elsewhere in Build-ReviewPacket, not via this generic
# loop.
$excludedTopLevelDirs = @("reports")
# Root-level (no directory segment) files worth reviewing by extension or
# exact name.
$includedRootExtensions = @(".md", ".yml", ".yaml", ".toml", ".json")
$includedRootFilenames = @("docker-compose.yml", "docker-compose.override.yml", ".env.example", ".gitignore")
# Generic dotenv EXAMPLE/TEMPLATE pattern (MED-008 repair cycle finding):
# `.env.test-environment.example`'s own extension is literally `.example`,
# absent from $includedRootExtensions, so it was silently omitted. A
# pattern (not another one-off name) so any future `.env.*.example`
# template is recognized automatically. The real `.env` never matches.
$rootDotenvExampleRegex = '^\.env(\.[^.]+)*\.example$'
# Auto-generated dependency lockfiles: kept as their own named case (see the
# diff-collection code below) purely for a clearer packet message ("this is
# an auto-generated lockfile", not just "see diff above") - the general
# diff-first policy just below already covers every OTHER modified/renamed/
# copied tracked file the same way, so no separate per-path list (like the
# former $noDuplicateFullContentPaths, which singled out only this script's
# own path) is needed any more.
$lockfileBasenames = @("package-lock.json", "yarn.lock", "pnpm-lock.yaml")

function ConvertTo-NormalizedReviewPath {
    # Canonical form used ONLY for set-membership comparison (never for
    # display - callers keep the original path for that). Collapses the
    # differences that would otherwise defeat the already-embedded dedup
    # below: backslash vs forward-slash (Windows `git`/PowerShell paths),
    # a redundant leading "./", and casing (Windows paths are
    # case-insensitive, so "Task.md" and "task.md" must dedup as the same
    # file even though Git itself is case-sensitive about it).
    param([string]$Path)
    $normalized = ($Path -replace '\\', '/').Trim('/')
    while ($normalized.StartsWith('./')) { $normalized = $normalized.Substring(2) }
    return $normalized.ToLowerInvariant()
}

function Remove-AlreadyEmbeddedOmissions {
    # A path currently embedded in $Sections (a governing document,
    # allowlisted evidence, or tracked/untracked file content) must never
    # also appear in $Omitted. The per-loop Add-Omitted calls in
    # Build-ReviewPacket only see one path at a time and have no way to
    # know a governing document (e.g. tasks/current/task.md) was already
    # embedded via its own dedicated section before the generic
    # tracked-file diff loop encounters that same path again and rejects
    # it as "not under a reviewed directory". Mutates $Omitted in place
    # (Clear + re-add) so every reference to the same List object -
    # including the one already captured in a returned packet hashtable -
    # sees the correction.
    param(
        [System.Collections.Generic.List[hashtable]]$Sections,
        [System.Collections.Generic.List[hashtable]]$Omitted
    )
    $embedded = [System.Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    foreach ($s in $Sections) {
        if ($s.Path) { [void]$embedded.Add((ConvertTo-NormalizedReviewPath $s.Path)) }
    }
    $kept = [System.Collections.Generic.List[hashtable]]::new()
    foreach ($o in $Omitted) {
        if (-not $embedded.Contains((ConvertTo-NormalizedReviewPath $o.Path))) {
            $kept.Add($o)
        }
    }
    $Omitted.Clear()
    foreach ($k in $kept) { $Omitted.Add($k) }
}

function Get-FenceLang {
    param([string]$Path)
    switch ([System.IO.Path]::GetExtension($Path).ToLowerInvariant()) {
        ".py"   { return "python" }
        ".json" { return "json" }
        ".md"   { return "markdown" }
        ".ps1"  { return "powershell" }
        ".ts"   { return "typescript" }
        ".tsx"  { return "tsx" }
        ".yml"  { return "yaml" }
        ".yaml" { return "yaml" }
        default { return "text" }
    }
}

function Test-ReviewRelevantPath {
    param([string]$RelNorm)
    $segments = $RelNorm -split '/'
    $topDir = $segments[0]

    if ($excludedTopLevelDirs -contains $topDir) { return $false }
    if ($includedTopLevelDirs -contains $topDir) { return $true }

    if ($segments.Count -eq 1) {
        if ($includedRootFilenames -contains $RelNorm) { return $true }
        if ($RelNorm -cmatch $rootDotenvExampleRegex) { return $true }
        $ext = [System.IO.Path]::GetExtension($RelNorm).ToLowerInvariant()
        if ($includedRootExtensions -contains $ext) { return $true }
    }

    return $false
}

function Get-ChangedLineRanges {
    <#
      Parses `git diff --unified=0` hunk headers for ONE path into the
      current-file (i.e. "+" side) line ranges that changed. --unified=0
      hunks report exactly the changed lines with no surrounding context,
      so every returned range is a genuine changed region, never diff
      context bleeding in. A pure-deletion hunk (count 0 on the + side)
      anchors a single-line marker at its insertion point, so a
      delete-only change still gets a location in the current file.
    #>
    param(
        [Parameter(Mandatory)][string]$RepoRoot,
        [Parameter(Mandatory)][string[]]$DiffRangeArg,
        [Parameter(Mandatory)][string]$RelPath
    )
    $hunkLines = @(& git -C $RepoRoot diff --unified=0 @DiffRangeArg -- $RelPath)
    $ranges = [System.Collections.Generic.List[object]]::new()
    foreach ($line in $hunkLines) {
        if ($line -match '^@@ -\d+(?:,\d+)? \+(?<start>\d+)(?:,(?<count>\d+))? @@') {
            $start = [int]$Matches['start']
            $count = if ($Matches['count']) { [int]$Matches['count'] } else { 1 }
            if ($count -eq 0) {
                $anchor = [Math]::Max($start, 1)
                $ranges.Add([PSCustomObject]@{ Start = $anchor; End = $anchor })
            } else {
                $ranges.Add([PSCustomObject]@{ Start = $start; End = ($start + $count - 1) })
            }
        }
    }
    return $ranges
}

function Merge-ContextWindows {
    <#
      Expands every changed-line range by +/-$ContextLines (clamped to the
      file's own bounds), then merges any overlapping/adjacent windows into
      one - so a packet reader never sees two excerpts that silently
      overlap or a gap smaller than the context margin itself.
    #>
    param(
        [Parameter(Mandatory)][object[]]$Ranges,
        [Parameter(Mandatory)][int]$ContextLines,
        [Parameter(Mandatory)][int]$TotalLines
    )
    $expanded = $Ranges | ForEach-Object {
        [PSCustomObject]@{
            Start = [Math]::Max(1, $_.Start - $ContextLines)
            End   = [Math]::Min($TotalLines, $_.End + $ContextLines)
        }
    } | Sort-Object Start
    $merged = [System.Collections.Generic.List[object]]::new()
    foreach ($r in $expanded) {
        if ($merged.Count -gt 0 -and $r.Start -le ($merged[$merged.Count - 1].End + 1)) {
            if ($r.End -gt $merged[$merged.Count - 1].End) { $merged[$merged.Count - 1].End = $r.End }
        } else {
            $merged.Add([PSCustomObject]@{ Start = $r.Start; End = $r.End })
        }
    }
    return $merged
}

# Below this many lines, a modified file's full current content costs less
# packet budget than a windowed excerpt would (window headers/boundaries add
# overhead relative to a small file) - always embed it whole rather than
# building excerpts for something already small.
$script:FullEmbedLineThreshold = 60
# Lines of untouched surrounding source kept on each side of a changed
# region when reporting WHICH lines changed - deliberately small, since
# the combined unified diff above already embeds 25 lines of real source
# context per hunk (see --unified=25 below); this only needs to be wide
# enough to describe a sensible enclosing region, not to re-duplicate
# that already-embedded text a second time (which is what made an
# earlier version of this excerpt strategy blow the packet budget).
$script:ExcerptContextLines = 6

function Get-SelfContainedFileExcerpt {
    <#
      Produces embeddable, self-contained context for ONE modified/renamed
      tracked file - never a pointer telling the reviewer to consult the
      working tree (see the MED-008 repair-cycle finding this replaces).
      Returns an object with Mode ("full-fallback" or "diff-plus-context")
      and the text to embed.

        - "full-fallback": the file is small enough (<= $FullEmbedLineThreshold
          lines) that its whole current content is embedded outright, or
          the changed-line-range logic could not run (unexpected git
          output, binary-ish diff, etc.) - the safe fallback is always
          full content, never a partial file with an unrepresented gap.
        - "diff-plus-context": for a LARGE file, one merged line-range
          window per changed region (built directly from this file's own
          changed-line ranges via Get-ChangedLineRanges + Merge-
          ContextWindows, so coverage is guaranteed by construction) -
          each window is reported by LINE RANGE, not by re-embedding the
          source text a second time. The actual text for every one of
          those lines is already fully present in the combined unified
          diff section above (--unified=25: 25 lines of real, embedded
          source context per hunk) - duplicating it again here was what
          made an earlier version of this excerpt strategy blow the
          packet's 950000-character budget across a long-lived branch's
          many large modified files. This mode is still fully
          self-contained: it never asks the reviewer to look at anything
          outside this packet, only at a section that is genuinely
          embedded elsewhere in it.
    #>
    param(
        [Parameter(Mandatory)][string]$RepoRoot,
        [Parameter(Mandatory)][string[]]$DiffRangeArg,
        [Parameter(Mandatory)][string]$RelPath,
        [Parameter(Mandatory)][string]$FullPath
    )
    $content = Get-Content -Raw -Encoding utf8 -LiteralPath $FullPath
    $lines = $content -split "`r?`n"
    $totalLines = $lines.Length

    if ($totalLines -le $script:FullEmbedLineThreshold) {
        return [PSCustomObject]@{ Mode = "full-fallback"; Content = $content; Windows = @() }
    }

    try {
        $ranges = Get-ChangedLineRanges -RepoRoot $RepoRoot -DiffRangeArg $DiffRangeArg -RelPath $RelPath
        if ($ranges.Count -eq 0) {
            return [PSCustomObject]@{ Mode = "full-fallback"; Content = $content; Windows = @() }
        }
        $windows = Merge-ContextWindows -Ranges $ranges -ContextLines $script:ExcerptContextLines -TotalLines $totalLines
        $parts = [System.Collections.Generic.List[string]]::new()
        foreach ($w in $windows) {
            $parts.Add("Changed region: current lines $($w.Start)-$($w.End) of $totalLines - the full source text for this range is embedded in full within the combined unified diff section above (--unified=25 context).")
        }
        return [PSCustomObject]@{ Mode = "diff-plus-context"; Content = ($parts -join "`n"); Windows = $windows }
    } catch {
        return [PSCustomObject]@{ Mode = "full-fallback"; Content = $content; Windows = @() }
    }
}

# Phrases that would tell a filesystem-less reviewer to consult content
# this packet does not actually embed (the exact MED-008 repair-cycle
# contract violation) - a packet must never contain any of these outside
# quoted application source (checked separately per-section, never over
# the whole assembled packet, so a file that legitimately contains one of
# these words in its own prose - e.g. this very script's comments - does
# not trip a false positive when quoted verbatim as changed-file content).
$script:UnsupportedReferencePatterns = @(
    'working tree',
    'available locally',
    'open the file',
    'inspect the repository',
    'see source file',
    'available in the working tree'
)

function Test-PacketHasUnsupportedReference {
    <#
      Scans tooling-authored packet text (section titles/bodies EXCLUDING
      the verbatim embedded diff/file-content payloads, which may
      legitimately quote these phrases as part of real source/comments)
      for language that would send a filesystem-less reviewer looking
      outside the packet. Returns a list of matches (title + phrase) -
      empty means clean.
    #>
    param([Parameter(Mandatory)][string]$Tooling_AuthoredText)
    $hits = [System.Collections.Generic.List[string]]::new()
    foreach ($pattern in $script:UnsupportedReferencePatterns) {
        if ($Tooling_AuthoredText -match [regex]::Escape($pattern)) {
            $hits.Add($pattern)
        }
    }
    return $hits
}

function Get-MarkdownSections {
    <#
      Splits markdown $Lines into sections at each ATX heading (# .. ######),
      returning 1-indexed [Start, End] line ranges per section (a section
      runs from its own heading line through the line before the next
      heading, or EOF). Content before the first heading is its own
      "(preamble)" section.
    #>
    # Not [Parameter(Mandatory)]: PowerShell's mandatory-parameter binding
    # validates array PARAMETERS element-wise, and a markdown file's own
    # blank lines are empty strings - a mandatory string[] here would
    # reject every real file with a blank line.
    param([string[]]$Lines)
    $sections = [System.Collections.Generic.List[object]]::new()
    $currentStart = 0
    $currentHeading = "(preamble)"
    for ($i = 0; $i -lt $Lines.Count; $i++) {
        if ($Lines[$i] -match '^#{1,6}\s+\S') {
            $sections.Add([PSCustomObject]@{ Heading = $currentHeading; Start = ($currentStart + 1); End = $i })
            $currentHeading = $Lines[$i].Trim()
            $currentStart = $i
        }
    }
    $sections.Add([PSCustomObject]@{ Heading = $currentHeading; Start = ($currentStart + 1); End = $Lines.Count })
    return $sections
}

function Get-CompactedGoverningDoc {
    <#
      Governing-document compaction (MED-008 repair cycle, packet-budget
      finding, item 16): a governing doc is ALWAYS embedded in full
      regardless of diff status by design - full content is strictly
      more useful to a reviewer than a diff. That is unchanged for any
      doc small enough to afford it, and for one that did NOT change in
      this diff range (a diff would show nothing anyway). Only when a
      governing doc BOTH changed in-range AND is large enough that full
      embedding meaningfully strains the packet budget does this replace
      it with: a table of contents (every heading, so the reviewer knows
      exactly what was omitted) plus the FULL current text of every
      section touched by the diff (never a truncated window mid-
      section) - still fully self-contained, never a working-tree
      reference, and never applied to tasks/current/task.md (acceptance
      criteria must never be summarized away).
    #>
    param(
        [Parameter(Mandatory)][string]$RepoRoot,
        [Parameter(Mandatory)][string[]]$DiffRangeArg,
        [Parameter(Mandatory)][string]$RelPath,
        [Parameter(Mandatory)][string]$Content,
        [int]$CompactionThreshold = 20000
    )
    if ($Content.Length -le $CompactionThreshold) {
        return [PSCustomObject]@{ Mode = "full"; Content = $Content }
    }
    $changedInRange = ((& git -C $RepoRoot diff --name-only -M @DiffRangeArg -- $RelPath) | Out-String).Trim()
    if ([string]::IsNullOrWhiteSpace($changedInRange)) {
        return [PSCustomObject]@{ Mode = "full"; Content = $Content }
    }
    $ranges = Get-ChangedLineRanges -RepoRoot $RepoRoot -DiffRangeArg $DiffRangeArg -RelPath $RelPath
    if ($ranges.Count -eq 0) {
        return [PSCustomObject]@{ Mode = "full"; Content = $Content }
    }
    $lines = $Content -split "`r?`n"
    $sections = Get-MarkdownSections -Lines $lines
    if ($sections.Count -le 1) {
        return [PSCustomObject]@{ Mode = "full"; Content = $Content }
    }
    $changedSectionIndices = [System.Collections.Generic.List[int]]::new()
    for ($i = 0; $i -lt $sections.Count; $i++) {
        $s = $sections[$i]
        $touched = @($ranges | Where-Object { $s.Start -le $_.End -and $s.End -ge $_.Start })
        if ($touched.Count -gt 0 -and -not $changedSectionIndices.Contains($i)) { $changedSectionIndices.Add($i) }
    }
    if ($changedSectionIndices.Count -eq 0) {
        return [PSCustomObject]@{ Mode = "full"; Content = $Content }
    }
    $toc = (($sections | ForEach-Object { $_.Heading }) -join "`n")
    $parts = [System.Collections.Generic.List[string]]::new()
    $parts.Add("Table of contents (every section in this document, in order - unchanged ones are omitted below to stay within the packet budget, never their acceptance-relevant content):`n$toc")
    foreach ($i in $changedSectionIndices) {
        $s = $sections[$i]
        $sectionText = (($lines[($s.Start - 1)..($s.End - 1)]) -join "`n")
        $parts.Add("--- Changed section (current lines $($s.Start)-$($s.End) of $($lines.Count)): $($s.Heading) ---`n$sectionText")
    }
    return [PSCustomObject]@{ Mode = "compact-changed-sections"; Content = ($parts -join "`n`n") }
}

function Build-ReviewPacket {
    <#
      Single source of truth for packet construction - used both by a real
      review run (against $root) and by -ValidateDiffCollection (against a
      disposable temporary repository). Never invokes Codex, never writes
      packet/prompt files, and never mutates the target repository's Git
      index or working tree - every Git command it runs is a read-only
      `status`/`diff`/`ls-files`/`rev-parse`/`merge-base`, addressed via
      `git -C $RepoRoot` rather than a process-wide `Set-Location`, so
      calling it against a disposable repo can never affect this repo (or
      the caller's current directory) and vice versa.
    #>
    param(
        [Parameter(Mandatory)][string]$RepoRoot,
        [string[]]$ProtectedBranches = @(),
        [switch]$Incremental,
        [string]$BaselineCommit,
        [string]$ToCommit,
        [switch]$ExcludeContextManifest,
        [switch]$IncludeVerboseEvidence,
        [bool]$TaskSpecificEvidenceGateEnabled = $false
    )

    $sections = [System.Collections.Generic.List[hashtable]]::new()
    $omitted = [System.Collections.Generic.List[hashtable]]::new()
    $reviewedCandidates = [System.Collections.Generic.List[string]]::new()
    $embeddedEvidence = [System.Collections.Generic.List[hashtable]]::new()
    $deletedFiles = [System.Collections.Generic.List[string]]::new()
    $renamedFiles = [System.Collections.Generic.List[hashtable]]::new()
    # Machine-readable inclusion-mode inventory (never embeds source
    # content itself) for every changed/added/renamed/deleted tracked
    # file - proves, per path, exactly how it was represented in the
    # packet (see "Packet inclusion inventory" section below).
    $inclusionInventory = [System.Collections.Generic.List[hashtable]]::new()

    function Add-InventoryEntry {
        param([string]$Path, [string]$Status, [int]$Tier, [string]$Mode, [int]$DiffChars = 0, [int]$ContextChars = 0, [int]$FullChars = 0, [string]$SourceHash = "", [string]$Coverage = "full")
        $inclusionInventory.Add(@{
            Path = $Path; Status = $Status; Tier = $Tier; Mode = $Mode
            DiffChars = $DiffChars; ContextChars = $ContextChars; FullChars = $FullChars
            SourceHash = $SourceHash; Coverage = $Coverage
        })
    }

    # Every tooling-AUTHORED string (section titles, explanatory notes) -
    # never raw embedded diff/file content, which may legitimately quote
    # one of $script:UnsupportedReferencePatterns as real source/comments -
    # collected here so it can be scanned, once, for language that would
    # send a filesystem-less reviewer looking outside this packet.
    $authoredNotes = [System.Collections.Generic.List[string]]::new()

    function Add-AuthoredNote {
        param([string]$Text)
        $authoredNotes.Add($Text)
    }

    function Add-Section {
        param([string]$Title, [string]$RelPath, [string]$Content, [int]$Tier)
        $sections.Add(@{ Title = $Title; Path = $RelPath; Content = $Content; Tier = $Tier })
        $authoredNotes.Add($Title)
    }

    function Add-Omitted {
        param([string]$RelPath, [string]$Reason)
        $omitted.Add(@{ Path = $RelPath; Reason = $Reason })
    }

    function Add-EvidenceSection {
        param([string]$RelPath, [string]$Title, [string]$Content, [int]$Tier, [string]$Description)
        if ($EvidenceAllowlist -notcontains $RelPath) {
            throw "Add-EvidenceSection called with '$RelPath', which is not in `$EvidenceAllowlist. Add it to the allowlist first - this function must never become a generic 'embed anything' escape hatch."
        }
        Add-Section -Title $Title -RelPath $RelPath -Content $Content -Tier $Tier
        $reviewedCandidates.Add($RelPath)
        $embeddedEvidence.Add(@{ Path = $RelPath; Description = $Description })
    }

    # --- Mode selection: uncommitted work relative to HEAD, or a clean tree
    # falling back to the committed range against a protected base branch.
    # `git status --short` (not a diff) inherently reports staged AND
    # unstaged changes, so this decision was never the part that missed
    # staged edits - only the diff/content COLLECTION below was. Generated
    # reports/ noise must never force uncommitted mode on its own, hence the
    # separate exclude-reports status check.
    $statusShort = ((& git -C $RepoRoot status --short) | Out-String).Trim()
    $statusShortExcludingReports = (
        (& git -C $RepoRoot status --short -- . ":(exclude)reports") | Out-String
    ).Trim()

    $mode = "uncommitted"
    $diffRangeArg = @("HEAD")
    $nothingToReviewReason = $null
    $baselineResolved = $null
    $toCommitResolved = $null

    # --- Incremental mode: diff from an explicit, already-reviewed
    # baseline commit to the current tree, instead of the full
    # merge-base-with-master diff -FullBranch (default) always re-embeds.
    # Uses a SINGLE git ref (not a range) for $diffRangeArg - exactly like
    # the default "uncommitted" mode above uses a bare "HEAD" - so `git
    # diff <ref>` naturally combines every commit since the baseline WITH
    # any currently staged/unstaged working-tree changes into one diff,
    # satisfying "uncommitted changes are still included" without a
    # second collection pass. Every validation failure below is a hard
    # `throw`, never a partially-built packet - an incremental review
    # with a wrong/unverifiable baseline is worse than no review at all,
    # since it would silently under-review the branch.
    if ($Incremental) {
        if ([string]::IsNullOrWhiteSpace($BaselineCommit)) {
            throw "Incremental mode requires -BaselineCommit (a commit hash/ref that was already reviewed to completion)."
        }
        & git -C $RepoRoot rev-parse --verify --quiet "$BaselineCommit^{commit}" *>$null
        if ($LASTEXITCODE -ne 0) {
            throw "Incremental mode: -BaselineCommit '$BaselineCommit' does not resolve to a valid commit in this repository."
        }
        $baselineResolved = ((& git -C $RepoRoot rev-parse $BaselineCommit) | Out-String).Trim()
        $actualHead = ((& git -C $RepoRoot rev-parse HEAD) | Out-String).Trim()
        if ([string]::IsNullOrWhiteSpace($ToCommit)) {
            $toCommitResolved = $actualHead
        } else {
            & git -C $RepoRoot rev-parse --verify --quiet "$ToCommit^{commit}" *>$null
            if ($LASTEXITCODE -ne 0) {
                throw "Incremental mode: -ToCommit '$ToCommit' does not resolve to a valid commit in this repository."
            }
            $toCommitResolved = ((& git -C $RepoRoot rev-parse $ToCommit) | Out-String).Trim()
            if ($toCommitResolved -ne $actualHead) {
                throw "Incremental mode: -ToCommit '$ToCommit' (resolves to $toCommitResolved) does not match the actual current HEAD ($actualHead). Refusing to review any target other than the real current HEAD - commit whatever this review should cover first."
            }
        }
        & git -C $RepoRoot merge-base --is-ancestor $baselineResolved $toCommitResolved
        if ($LASTEXITCODE -ne 0) {
            throw "Incremental mode: baseline commit '$baselineResolved' is not an ancestor of target commit '$toCommitResolved'. A baseline must be an already-reviewed point strictly behind the review target."
        }
        $mode = "incremental"
        $diffRangeArg = @($baselineResolved)
    } elseif ([string]::IsNullOrWhiteSpace($statusShortExcludingReports)) {
        $baseBranch = $null
        foreach ($candidate in $ProtectedBranches) {
            & git -C $RepoRoot rev-parse --verify --quiet $candidate *>$null
            if ($LASTEXITCODE -eq 0) { $baseBranch = $candidate; break }
        }
        if (-not $baseBranch) {
            return @{
                Mode = "nothing-to-review"
                NothingToReviewReason = "No uncommitted changes and no protected base branch found locally - nothing to review."
                DiffRangeArg = @(); StatusShort = $statusShort; DiffStat = ""
                Sections = $sections; Omitted = $omitted; EmbeddedEvidence = $embeddedEvidence
                ReviewedCandidates = $reviewedCandidates; Deleted = $deletedFiles; Renamed = $renamedFiles
                MissingGoverningDocsCount = 0; GoverningDocsCount = $governingDocs.Count
            }
        }
        $mergeBase = ((& git -C $RepoRoot merge-base HEAD $baseBranch) | Out-String).Trim()
        $headRev = ((& git -C $RepoRoot rev-parse HEAD) | Out-String).Trim()
        if ($mergeBase -eq $headRev) {
            return @{
                Mode = "nothing-to-review"
                NothingToReviewReason = "No uncommitted changes and no commits ahead of '$baseBranch' - nothing to review."
                DiffRangeArg = @(); StatusShort = $statusShort; DiffStat = ""
                Sections = $sections; Omitted = $omitted; EmbeddedEvidence = $embeddedEvidence
                ReviewedCandidates = $reviewedCandidates; Deleted = $deletedFiles; Renamed = $renamedFiles
                MissingGoverningDocsCount = 0; GoverningDocsCount = $governingDocs.Count
            }
        }
        $diffRangeArg = @("$mergeBase..HEAD")
        $mode = "clean-committed-range"
    }

    # --- Tier 1: review-mode header - states in the packet itself (not just
    # this script's own comments) what kind of review this is, so Codex
    # never has to guess whether "unchanged" claims are trustworthy. ------
    if ($mode -eq "incremental") {
        $headerLines = @(
            "This is an INCREMENTAL review, not a full-branch review.",
            "",
            "- Baseline commit (already reviewed to completion): $baselineResolved",
            "- Target commit (current HEAD): $toCommitResolved",
            "- Diff range collected: everything reachable from '$baselineResolved' to the current working tree (commits + any staged/unstaged changes on top)",
            "- Tier legend for this packet:",
            "  - Tier 1: governing docs, this header, git status/diff, every file touched by the incremental diff, quality/migration evidence, the changed-file completeness manifest - never dropped",
            "  - Tier 2: fixed auth context files not already covered by the diff, compact Git-derived baseline evidence, frontend-unchanged evidence - dropped only if the packet cannot otherwise fit under budget",
            "  - Tier 3: anything else - dropped first under budget pressure",
            "- Do not request the full contents of files outside this packet on the theory that 'unchanged' cannot be trusted without them: the baseline evidence section below is Git-derived (commit hashes, blob hashes) precisely so unchanged state is verifiable without re-embedding it.",
            "- The quality-gate and migration evidence sections below are COMPACT summaries, not the full raw report text: each is deterministically extracted from that report's own 'Machine-readable summary' block, plus a SHA-256 hash and character count of the complete raw file on disk. Extraction hard-fails before this review would even run if a required marker is missing or if any extracted result is not PASS - so a compact summary present in this packet is exactly as trustworthy as the full raw log would be. This is an intentional evidence-compaction choice (see run-review.ps1's -IncludeVerboseEvidence), never treat the absence of the raw Docker/Alembic log text as an omission worth a REVIEW_INCOMPLETE.",
            "- Only report REVIEW_INCOMPLETE if a specific file this incremental diff actually touched, or a specific fixed auth-context file, is missing from this packet - not for optional/unrelated repository content, and not for the raw (non-compact) form of the quality/migration evidence."
        ) -join "`n"
        Add-Section -Title "Review mode: incremental" -RelPath "(review mode header)" -Content $headerLines -Tier 1
    }

    # --- Tier 1: governing docs + task ------------------------------------------------
    $missingGoverningDocs = [System.Collections.Generic.List[string]]::new()
    foreach ($doc in $governingDocs) {
        $full = Join-Path $RepoRoot $doc
        $displayPath = $doc -replace '\\', '/'
        if (Test-Path $full) {
            $content = Get-Content -Raw -Encoding utf8 -Path $full
            # tasks/current/task.md is never compacted - acceptance
            # criteria must always be fully visible (task item 16).
            $compacted = if ($displayPath -eq "tasks/current/task.md") {
                [PSCustomObject]@{ Mode = "full"; Content = $content }
            } else {
                Get-CompactedGoverningDoc -RepoRoot $RepoRoot -DiffRangeArg $diffRangeArg -RelPath $displayPath -Content $content
            }
            $docFence = Get-SafeFence -Content $compacted.Content
            $modeSuffix = if ($compacted.Mode -eq "full") { "" } else { " ($($compacted.Mode))" }
            Add-Section -Title "Governing document: $displayPath$modeSuffix" -RelPath $displayPath `
                -Content "$docFence$(Get-FenceLang $doc)`n$($compacted.Content)`n$docFence" -Tier 1
            $reviewedCandidates.Add($displayPath)
        } else {
            Add-Section -Title "Governing document: $displayPath" -RelPath $displayPath `
                -Content "NOT FOUND at $displayPath." -Tier 1
            $missingGoverningDocs.Add($displayPath)
            Add-Omitted -RelPath $displayPath -Reason "not found on disk"
        }
    }

    # Paths already embedded via a dedicated section above (currently: only
    # governing docs) - the generic untracked/renamed/tracked-changed-file
    # loops below must skip these entirely rather than embedding them a
    # SECOND time. A governing doc like ARCHITECTURE.md or SECURITY.md is a
    # root-level .md file, which Test-ReviewRelevantPath treats as generically
    # reviewable - so whenever one of them also appears in `git diff
    # --name-status` (normal on a long-running branch), the generic loop
    # would otherwise add a second "Tracked changed file" section with the
    # exact same content, wasting packet budget and confusing the reviewer
    # with duplicate context for the same file.
    $alreadyEmbeddedNormalizedPaths = [System.Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    foreach ($c in $reviewedCandidates) { [void]$alreadyEmbeddedNormalizedPaths.Add((ConvertTo-NormalizedReviewPath $c)) }

    # --- Tier 1: git status / diff stat ------------------------------------------------
    Add-Section -Title "git status --short" -RelPath "(git status --short)" `
        -Content "$fence`n$statusShort`n$fence" -Tier 1

    $diffStat = ((& git -C $RepoRoot diff --stat -M @diffRangeArg) | Out-String).Trim()
    if ([string]::IsNullOrWhiteSpace($diffStat)) { $diffStat = "(no diff in range - all changes are untracked new files; see below)" }
    Add-Section -Title "git diff --stat -M $diffRangeArg" -RelPath "(git diff --stat)" `
        -Content "$fence`n$diffStat`n$fence" -Tier 1

    # --- Tier 1: full unified diff, relative to the SAME baseline used for
    # the file list below - staged and unstaged tracked changes combined,
    # never a bare working-tree-vs-index diff. Tier 1 (not 2) unconditionally:
    # the whole diff is exactly the evidence a review cannot meaningfully
    # proceed without, in every mode. ------------------------------------------------
    $baselineDescription = switch ($mode) {
        "uncommitted"          { "HEAD (staged + unstaged combined)" }
        "incremental"          { "the review baseline commit $baselineResolved (staged + unstaged combined)" }
        default                 { "the merge-base commit" }
    }
    # Wholly-added tracked files (git status "A") are excluded from THIS
    # diff via pathspec and diffed separately below with --unified=0 (a
    # bare "every line is new" hunk, no surrounding context) - the
    # per-file "Tracked changed file (full current content)" section
    # created later in this function already embeds that same file's
    # complete final content in full, so a --unified=25 rendering of a
    # pure addition here would be near-total duplication (every line
    # appears twice in the packet for zero additional review value,
    # since there is no "before" state to contrast against). Modified/
    # renamed/deleted files keep their full --unified=25 context here,
    # where the delta itself (not just the final state) is the evidence
    # that matters. This does not weaken Tier 1/completeness: added files
    # remain Tier 1 via their own per-file section either way (see the
    # changed-file completeness validation below, which checks for a
    # per-PATH section, not this combined diff section).
    $addedFilePaths = [System.Collections.Generic.List[string]]::new()
    foreach ($line in @(& git -C $RepoRoot diff --name-status -M @diffRangeArg)) {
        if ([string]::IsNullOrWhiteSpace($line)) { continue }
        $fields = $line -split "`t"
        if ($fields[0] -eq "A") { $addedFilePaths.Add($fields[1]) }
    }
    # Governing docs (MED-008 repair cycle, self-contained-packet finding):
    # each one is ALWAYS embedded in full via its own dedicated "Governing
    # document: ..." section above, regardless of whether it changed in
    # this range - so when one of them (e.g. ARCHITECTURE.md, SECURITY.md)
    # is ALSO a modified tracked file, its diff hunk here would just
    # duplicate content already fully present elsewhere in the packet, at
    # real cost (governing docs run hundreds to low-thousands of lines).
    # Excluded from the combined diff the same way added files are, for
    # the same reason: full current content is a strict superset of a
    # diff and is already guaranteed present.
    $governingDocPathspecExclusions = $governingDocs | Where-Object { Test-Path (Join-Path $RepoRoot $_) } | ForEach-Object { ":(exclude)$($_ -replace '\\','/')" }
    $diffPathspecExclusions = @($addedFilePaths | ForEach-Object { ":(exclude)$_" }) + $governingDocPathspecExclusions
    # `reports/` (Codex repair finding, further double-embedding fix): the
    # only tracked file under it is reports/quality-gates-latest.md, which
    # is ALSO separately embedded via Get-CompactEvidence/Add-EvidenceSection
    # below - a raw, uncommitted regeneration of that report (hundreds of
    # lines, changing on every quality-gate run) has no business appearing
    # a second time, in full, inside this general diff. $excludedTopLevelDirs
    # already excludes "reports" from the general file-scanning/candidate
    # collection above; this pathspec exclusion is the same exclusion
    # applied to the raw diff command itself, which was never wired to it.
    $fullDiffLines = & git -C $RepoRoot diff --no-ext-diff -M --unified=25 @diffRangeArg -- . @diffPathspecExclusions ":(exclude)reports"
    $fullDiff = ($fullDiffLines | Out-String).Trim()
    if ([string]::IsNullOrWhiteSpace($fullDiff)) { $fullDiff = "(empty relative to $baselineDescription, after excluding wholly-added files below - either no tracked-file changes at all, or every tracked change in range is itself a wholly-added file.)" }
    $addedFilesNote = if ($addedFilePaths.Count -gt 0) {
        "`n`nWholly-added files ($($addedFilePaths.Count)) are intentionally NOT re-diffed here (this would just repeat every line as a `"+`" addition with zero prior state to contrast against) - each has its own full-content `"Tracked changed file`"/`"Untracked file`" section below instead, which is the complete review evidence for a pure addition:`n" + ($addedFilePaths -join "`n")
    } else { "" }
    $diffFence = Get-SafeFence -Content $fullDiff
    Add-Section -Title "git diff --no-ext-diff -M --unified=25 $diffRangeArg (tracked MODIFIED/renamed/deleted file changes, relative to $baselineDescription - wholly-added files are excluded here, see note)" -RelPath "(git diff)" `
        -Content "$diffFence`ndiff`n$fullDiff`n$diffFence$addedFilesNote" -Tier 1

    # In Incremental mode, every file the diff touches is Tier 1 (never
    # droppable) - the whole point of this mode is that nothing the
    # current repair actually changed can be silently omitted. In
    # FullBranch mode, the default stays Tier 3 (droppable), same as
    # before this mode existed - only $securityCriticalHints/
    # $authTestCoverageHints-matched paths are pinned to Tier 1 there.
    $defaultChangedFileTier = if ($mode -eq "incremental") { 1 } else { 3 }

    # --- Untracked files: enumerate, then split into relevant/excluded ------------------
    $untrackedAll = @(& git -C $RepoRoot ls-files --others --exclude-standard)
    $untrackedList = ($untrackedAll | Sort-Object)
    $untrackedListing = if ($untrackedList.Count -gt 0) { ($untrackedList -join "`n") } else { "(none)" }
    Add-Section -Title "Untracked files (all, names only)" -RelPath "(git ls-files --others)" `
        -Content "$fence`n$untrackedListing`n$fence" -Tier 1

    $relevantFiles = [System.Collections.Generic.List[string]]::new()
    foreach ($rel in $untrackedList) {
        $relNorm = $rel -replace '\\', '/'

        if ($alreadyEmbeddedNormalizedPaths.Contains((ConvertTo-NormalizedReviewPath $relNorm))) {
            continue
        }
        if (-not (Test-PathInsideRepoRoot -Root $RepoRoot -RelativePath $rel)) {
            Add-Omitted -RelPath $relNorm -Reason "outside repository root - refused"
            continue
        }
        if (Test-ExcludedRelativePath -RelativePath $relNorm) {
            Add-Omitted -RelPath $relNorm -Reason "excluded: secret/credential/build-artifact/binary-type path"
            continue
        }
        if (-not (Test-ReviewRelevantPath -RelNorm $relNorm)) {
            Add-Omitted -RelPath $relNorm -Reason "not under a reviewed directory or a recognized root config/doc type"
            continue
        }

        $fullPath = Join-Path $RepoRoot $rel
        if (-not (Test-Path -LiteralPath $fullPath -PathType Leaf)) {
            Add-Omitted -RelPath $relNorm -Reason "listed as untracked but not readable as a file"
            continue
        }
        if (Test-BinaryFile -Path $fullPath) {
            Add-Omitted -RelPath $relNorm -Reason "binary file - not embedded as text"
            continue
        }

        $relevantFiles.Add($relNorm)
    }

    foreach ($relNorm in $relevantFiles) {
        $fullPath = Join-Path $RepoRoot $relNorm
        $content = Get-Content -Raw -Encoding utf8 -LiteralPath $fullPath
        $tier = $defaultChangedFileTier
        foreach ($hint in ($securityCriticalHints + $authTestCoverageHints)) {
            if ($relNorm.EndsWith($hint)) { $tier = 1; break }
        }
        $untrackedFence = Get-SafeFence -Content $content
        Add-Section -Title "Untracked file: $relNorm" -RelPath $relNorm `
            -Content "$untrackedFence$(Get-FenceLang $relNorm)`n$content`n$untrackedFence" -Tier $tier
        if (-not $reviewedCandidates.Contains($relNorm)) { $reviewedCandidates.Add($relNorm) }
    }

    # --- Tracked changes: ONE pass over `git diff --name-status -M`
    # relative to the same $diffRangeArg baseline as the diff/stat above.
    # This is the fix for the staged-change omission: --name-status HEAD
    # (or --name-status <mergeBase>..HEAD) reports the full working-tree
    # state - additions, modifications, deletions, and renames, combining
    # any staged and unstaged layers on a given file into that file's one
    # final entry - never a separate `git diff --cached` pass concatenated
    # with a separate `git diff` pass, which could represent (or omit) a
    # mixed-state file inconsistently. ------------------------------------------------
    $nameStatusLines = @(& git -C $RepoRoot diff --name-status -M @diffRangeArg)
    foreach ($line in $nameStatusLines) {
        if ([string]::IsNullOrWhiteSpace($line)) { continue }
        $fields = $line -split "`t"
        $statusCode = $fields[0]

        if ($statusCode.StartsWith("R") -or $statusCode.StartsWith("C")) {
            $oldRel = $fields[1] -replace '\\', '/'
            $newRel = $fields[2] -replace '\\', '/'
            $kind = if ($statusCode.StartsWith("R")) { "renamed" } else { "copied" }

            if ($alreadyEmbeddedNormalizedPaths.Contains((ConvertTo-NormalizedReviewPath $newRel))) {
                continue
            }
            if (-not (Test-PathInsideRepoRoot -Root $RepoRoot -RelativePath $fields[2])) {
                Add-Omitted -RelPath $newRel -Reason "outside repository root - refused"
                continue
            }
            if (Test-ExcludedRelativePath -RelativePath $newRel) {
                Add-Omitted -RelPath $newRel -Reason "excluded: secret/credential/build-artifact/binary-type path"
                continue
            }
            if (-not (Test-ReviewRelevantPath -RelNorm $newRel)) {
                Add-Omitted -RelPath $newRel -Reason "not under a reviewed directory or a recognized root config/doc type"
                continue
            }

            $renamedFiles.Add(@{ OldPath = $oldRel; NewPath = $newRel; Status = $statusCode })

            $fullPath = Join-Path $RepoRoot $fields[2]
            if (-not (Test-Path -LiteralPath $fullPath -PathType Leaf)) {
                Add-Omitted -RelPath $newRel -Reason "listed as $kind but not readable as a file"
                continue
            }
            if (Test-BinaryFile -Path $fullPath) {
                Add-Omitted -RelPath $newRel -Reason "binary file - not embedded as text ($kind from $oldRel)"
                continue
            }

            $tier = $defaultChangedFileTier
            foreach ($hint in ($securityCriticalHints + $authTestCoverageHints)) {
                if ($newRel.EndsWith($hint)) { $tier = 1; break }
            }
            $excerpt = Get-SelfContainedFileExcerpt -RepoRoot $RepoRoot -DiffRangeArg $diffRangeArg -RelPath $newRel -FullPath $fullPath
            $sourceHash = (Get-FileHash -LiteralPath $fullPath -Algorithm SHA256).Hash
            $modeLabel = "renamed-diff-plus-context"
            $renamedNote = "Source SHA-256: $sourceHash`nSelf-contained embedded context below ($modeLabel/$($excerpt.Mode))."
            Add-AuthoredNote -Text $renamedNote
            $renamedContentFence = Get-SafeFence -Content $excerpt.Content
            Add-Section -Title "Tracked $kind file ($modeLabel, $($excerpt.Mode)): $oldRel -> $newRel ($statusCode)" -RelPath $newRel `
                -Content "$renamedNote`n$renamedContentFence$(Get-FenceLang $newRel)`n$($excerpt.Content)`n$renamedContentFence" -Tier $tier
            Add-InventoryEntry -Path $newRel -Status $statusCode -Tier $tier -Mode "$modeLabel/$($excerpt.Mode)" `
                -ContextChars $excerpt.Content.Length -FullChars $excerpt.Content.Length -SourceHash $sourceHash
            if (-not $reviewedCandidates.Contains($newRel)) { $reviewedCandidates.Add($newRel) }
            continue
        }

        $rel = $fields[1]
        $relNorm = $rel -replace '\\', '/'

        if ($statusCode -eq "D") {
            # Deleted files have no on-disk content to embed - the removed
            # content is already fully visible in the unified diff above.
            # This is metadata, not an omission (it WAS reviewed, via the
            # diff), so it never goes into $omitted.
            if (-not (Test-ExcludedRelativePath -RelativePath $relNorm)) {
                $deletedFiles.Add($relNorm)
            }
            continue
        }

        if ($alreadyEmbeddedNormalizedPaths.Contains((ConvertTo-NormalizedReviewPath $relNorm))) {
            continue
        }
        if (-not (Test-PathInsideRepoRoot -Root $RepoRoot -RelativePath $rel)) {
            Add-Omitted -RelPath $relNorm -Reason "outside repository root - refused"
            continue
        }
        if (Test-ExcludedRelativePath -RelativePath $relNorm) {
            Add-Omitted -RelPath $relNorm -Reason "excluded: secret/credential/build-artifact/binary-type path"
            continue
        }
        if (-not (Test-ReviewRelevantPath -RelNorm $relNorm)) {
            Add-Omitted -RelPath $relNorm -Reason "not under a reviewed directory or a recognized root config/doc type"
            continue
        }

        $fullPath = Join-Path $RepoRoot $rel
        if (-not (Test-Path -LiteralPath $fullPath -PathType Leaf)) {
            Add-Omitted -RelPath $relNorm -Reason "listed as changed ($statusCode) but not readable as a file - possibly deleted"
            continue
        }
        if (Test-BinaryFile -Path $fullPath) {
            Add-Omitted -RelPath $relNorm -Reason "binary file - not embedded as text"
            continue
        }

        $tier = $defaultChangedFileTier
        foreach ($hint in ($securityCriticalHints + $authTestCoverageHints)) {
            if ($relNorm.EndsWith($hint)) { $tier = 1; break }
        }
        if ($statusCode -eq "A") {
            # Wholly-added file: excluded from the combined diff above (see
            # its own note - "every line is new" would just be duplication
            # the other direction), so full current content here is the
            # ONLY place its content is reviewable. Always embedded in full.
            $content = Get-Content -Raw -Encoding utf8 -LiteralPath $fullPath
            $changedContentFence = Get-SafeFence -Content $content
            Add-Section -Title "Tracked changed file ($statusCode, full-added, full current content - staged+unstaged combined): $relNorm" -RelPath $relNorm `
                -Content "$changedContentFence$(Get-FenceLang $relNorm)`n$content`n$changedContentFence" -Tier $tier
            Add-InventoryEntry -Path $relNorm -Status $statusCode -Tier $tier -Mode "full-added" -FullChars $content.Length `
                -SourceHash (Get-FileHash -LiteralPath $fullPath -Algorithm SHA256).Hash
        } elseif ($lockfileBasenames -contains [System.IO.Path]::GetFileName($relNorm)) {
            # Auto-generated dependency lockfile, MODIFIED (not added): its
            # actual delta is already fully visible in the combined unified
            # diff above (never excluded from that diff the way added files
            # are) - a second full-file dump here would just repeat, at
            # enormous size, content the diff already showed cheaply.
            # Still counted as reviewed/Tier<=2 for completeness purposes.
            $lockfileNote = "Not re-embedded in full - this is an auto-generated dependency lockfile. Its actual change is already fully shown in the combined unified diff section above (it is a MODIFIED file, never excluded from that diff)."
            Add-AuthoredNote -Text $lockfileNote
            Add-Section -Title "Tracked changed file ($statusCode, diff-only): $relNorm (auto-generated lockfile)" -RelPath $relNorm `
                -Content $lockfileNote -Tier $tier
            Add-InventoryEntry -Path $relNorm -Status $statusCode -Tier $tier -Mode "diff-only" -Coverage "diff-above"
        } else {
            # Self-contained excerpt policy (MED-008 repair cycle: replaces
            # the prior "see combined diff above / working tree" pointer,
            # which contradicted the review prompt's "no filesystem access"
            # contract - a reviewer with no working tree cannot follow that
            # pointer). Every modified/renamed/copied tracked file now gets
            # an embedded, self-contained excerpt (Get-SelfContainedFileExcerpt):
            # full current content for small files, or merged context
            # windows built directly from this file's own changed-line
            # ranges for larger ones - guaranteed to cover every changed
            # line, never a reference to unavailable working-tree content.
            # The combined unified diff above remains authoritative for the
            # EXACT added/removed lines; this excerpt supplies the current,
            # embedded surrounding source context around them.
            $excerpt = Get-SelfContainedFileExcerpt -RepoRoot $RepoRoot -DiffRangeArg $diffRangeArg -RelPath $relNorm -FullPath $fullPath
            $sourceHash = (Get-FileHash -LiteralPath $fullPath -Algorithm SHA256).Hash
            $excerptNote = "Source SHA-256: $sourceHash`nSelf-contained embedded context below ($($excerpt.Mode)) - the combined unified diff above is authoritative for exact changed lines."
            Add-AuthoredNote -Text $excerptNote
            $excerptFence = Get-SafeFence -Content $excerpt.Content
            Add-Section -Title "Tracked changed file ($statusCode, $($excerpt.Mode)): $relNorm" -RelPath $relNorm `
                -Content "$excerptNote`n$excerptFence$(Get-FenceLang $relNorm)`n$($excerpt.Content)`n$excerptFence" -Tier $tier
            Add-InventoryEntry -Path $relNorm -Status $statusCode -Tier $tier -Mode $excerpt.Mode `
                -ContextChars $excerpt.Content.Length -SourceHash $sourceHash
        }
        if (-not $reviewedCandidates.Contains($relNorm)) { $reviewedCandidates.Add($relNorm) }
    }

    if ($deletedFiles.Count -gt 0) {
        $deletedListing = (($deletedFiles | Sort-Object -Unique)) -join "`n"
        Add-Section -Title "Deleted tracked files (deleted-diff, removed relative to $baselineDescription)" -RelPath "(deleted files)" `
            -Content "$fence`n$deletedListing`n$fence" -Tier 1
        foreach ($deletedPath in ($deletedFiles | Sort-Object -Unique)) {
            Add-InventoryEntry -Path $deletedPath -Status "D" -Tier 1 -Mode "deleted-diff" -Coverage "diff-above"
        }
    }
    if ($renamedFiles.Count -gt 0) {
        $renameListing = ($renamedFiles | ForEach-Object { "$($_.Status): $($_.OldPath) -> $($_.NewPath)" }) -join "`n"
        Add-Section -Title "Renamed/copied tracked files" -RelPath "(renamed files)" `
            -Content "$fence`n$renameListing`n$fence" -Tier 1
    }

    # --- Tier 1: quality-gate report / test output / migration / completion report -----
    # Both paths here are in $EvidenceAllowlist - embedded via Add-EvidenceSection
    # so they are never also left in the final omitted list (see the dedup pass
    # below), even though the generic reports/ collection pass above may have
    # already recorded them there.
    $qualityGatePath = Join-Path $RepoRoot "reports\quality-gates-latest.md"
    if (Test-Path $qualityGatePath) {
        $qgContent = Get-Content -Raw -Encoding utf8 -Path $qualityGatePath
        if ($IncludeVerboseEvidence) {
            $qgFence = Get-SafeFence -Content $qgContent
            $qgSectionContent = "$qgFence`n$qgContent`n$qgFence"
        } else {
            $qgEvidence = Get-CompactEvidence -RawContent $qgContent -RelPath "reports/quality-gates-latest.md" `
                -RequiredKeys @("overall_result", "backend_unit_test_count", "backend_integration_test_count", "backend_total_test_count") `
                -PassKeys @("overall_result")
            $qgFence = Get-SafeFence -Content $qgEvidence.CompactContent
            $qgSectionContent = "$qgFence`n$($qgEvidence.CompactContent)`n$qgFence"
        }
        Add-EvidenceSection -RelPath "reports/quality-gates-latest.md" `
            -Title "Latest quality-gate report (reports/quality-gates-latest.md)" `
            -Content $qgSectionContent -Tier 1 `
            -Description "Latest official quality-gate run output (ruff/mypy/pytest/frontend/Docker checks) - $(if ($IncludeVerboseEvidence) { 'full raw report' } else { 'compact, hash-verified summary (see -IncludeVerboseEvidence for the full raw report)' })."
        Add-Section -Title "Test output" -RelPath "(test output)" `
            -Content "Included within the quality-gate report above (see the backend-pytest section)." -Tier 1
    } else {
        Add-Section -Title "Latest quality-gate report" -RelPath "reports/quality-gates-latest.md" `
            -Content "NOT AVAILABLE - reports/quality-gates-latest.md does not exist." -Tier 1
        Add-Section -Title "Test output" -RelPath "(test output)" `
            -Content "NOT AVAILABLE - no quality-gate report to source it from." -Tier 1
        Add-Omitted -RelPath "reports/quality-gates-latest.md" -Reason "not found"
    }

    $migrationReportPath = Join-Path $RepoRoot "reports\migration-validation-latest.md"
    if (Test-Path $migrationReportPath) {
        $migrationContent = Get-Content -Raw -Encoding utf8 -Path $migrationReportPath
        if ($IncludeVerboseEvidence) {
            $migFence = Get-SafeFence -Content $migrationContent
            $migSectionContent = "$migFence`n$migrationContent`n$migFence"
        } else {
            $migEvidence = Get-CompactEvidence -RawContent $migrationContent -RelPath "reports/migration-validation-latest.md" `
                -RequiredKeys @("target_revision", "upgrade_result", "downgrade_result", "reupgrade_result", "provider_exclusion_constraint", "room_exclusion_constraint") `
                -PassKeys @("upgrade_result", "downgrade_result", "reupgrade_result", "provider_exclusion_constraint", "room_exclusion_constraint")
            $migFence = Get-SafeFence -Content $migEvidence.CompactContent
            $migSectionContent = "$migFence`n$($migEvidence.CompactContent)`n$migFence"
        }
        Add-EvidenceSection -RelPath "reports/migration-validation-latest.md" `
            -Title "Migration upgrade/downgrade output (reports/migration-validation-latest.md)" `
            -Content $migSectionContent -Tier 1 `
            -Description "Alembic upgrade/downgrade/re-upgrade validation transcript - $(if ($IncludeVerboseEvidence) { 'full raw report' } else { 'compact, hash-verified summary (see -IncludeVerboseEvidence for the full raw report)' })."
    } else {
        Add-Section -Title "Migration upgrade/downgrade output" -RelPath "(migration validation output)" `
            -Content "NOT AVAILABLE - reports/migration-validation-latest.md does not exist." -Tier 1
        Add-Omitted -RelPath "reports/migration-validation-latest.md" -Reason "not found"
    }

    # --- MED-008 persisted acceptance evidence (Codex repair finding:
    # smoke/Playwright/backup-restore/runtime checks were run live but
    # never persisted, so a review could not verify they had actually
    # happened). Same Get-CompactEvidence pattern as quality-gates/
    # migration above, PLUS a freshness check: each report's own
    # `git_commit` field must match the actual commit under review here -
    # never a stale PASS report left over from an earlier commit.
    #
    # Scoped to $TaskSpecificEvidenceGateEnabled (Codex repair finding: this
    # previously ran for EVERY review regardless of task, so any non-MED-008
    # review sharing a repo with stale/missing MED-008 reports would either
    # be blocked or made to throw on staleness for evidence that has nothing
    # to do with the task actually under review). When disabled, these five
    # report paths are simply left out of the packet entirely - they fall
    # through to the ordinary reports/ directory exclusion like any other
    # generated file, never specially embedded, checked, or flagged.
    $effectiveTargetCommit = if ($toCommitResolved) { $toCommitResolved } else { ((& git -C $RepoRoot rev-parse HEAD) | Out-String).Trim() }
    if ($TaskSpecificEvidenceGateEnabled) {
        $med008EvidenceDir = "reports\feature-med-008-internal-test-environment-e2e-stabilization"
        $med008EvidenceSpecs = @(
            @{
                File         = "smoke-validation.md"
                Title        = "MED-008 smoke test evidence"
                RequiredKeys = @("evidence_type", "git_commit", "overall_result", "steps_total", "steps_passed", "steps_failed")
                PassKeys     = @("overall_result")
            },
            @{
                File         = "playwright-validation.md"
                Title        = "MED-008 Playwright E2E evidence"
                RequiredKeys = @("evidence_type", "git_commit", "overall_result", "tests_total", "tests_passed", "tests_failed")
                PassKeys     = @("overall_result")
            },
            @{
                File         = "backup-restore-validation.md"
                Title        = "MED-008 backup/restore evidence"
                RequiredKeys = @("evidence_type", "git_commit", "overall_result", "backup_result", "restore_result")
                PassKeys     = @("overall_result")
            },
            @{
                File         = "runtime-validation.md"
                Title        = "MED-008 runtime/restart evidence"
                RequiredKeys = @("evidence_type", "git_commit", "overall_result", "documented_env_file_only", "shell_exported_seed_variables")
                PassKeys     = @("overall_result")
            },
            @{
                File         = "acceptance-summary.md"
                Title        = "MED-008 acceptance summary"
                RequiredKeys = @("task_id", "git_commit", "overall_result", "blocker_defects_open", "critical_defects_open")
                PassKeys     = @("overall_result")
            }
        )
        foreach ($spec in $med008EvidenceSpecs) {
            $evidencePath = Join-Path $RepoRoot "$med008EvidenceDir\$($spec.File)"
            $evidenceRelPath = "$($med008EvidenceDir -replace '\\', '/')/$($spec.File)"
            if (Test-Path $evidencePath) {
                $evidenceContent = Get-Content -Raw -Encoding utf8 -Path $evidencePath
                if ($IncludeVerboseEvidence) {
                    $evFence = Get-SafeFence -Content $evidenceContent
                    $evSectionContent = "$evFence`n$evidenceContent`n$evFence"
                } else {
                    $evidence = Get-CompactEvidence -RawContent $evidenceContent -RelPath $evidenceRelPath `
                        -RequiredKeys $spec.RequiredKeys -PassKeys $spec.PassKeys
                    $embeddedCommit = $evidence.Fields["git_commit"]
                    if ($embeddedCommit -ne $effectiveTargetCommit) {
                        throw "MED-008 evidence '$evidenceRelPath' is STALE: embedded git_commit '$embeddedCommit' does not match the current review target '$effectiveTargetCommit'. Regenerate this report against the current HEAD before running the review - a stale PASS report can never be presented to Codex as covering this commit."
                    }
                    $evFence = Get-SafeFence -Content $evidence.CompactContent
                    $evSectionContent = "$evFence`n$($evidence.CompactContent)`n$evFence"
                }
                Add-EvidenceSection -RelPath $evidenceRelPath -Title "$($spec.Title) ($evidenceRelPath)" `
                    -Content $evSectionContent -Tier 1 `
                    -Description "MED-008 acceptance evidence - $(if ($IncludeVerboseEvidence) { 'full raw report' } else { 'compact, hash-verified, freshness-checked summary' })."
            } else {
                Add-Section -Title $spec.Title -RelPath $evidenceRelPath `
                    -Content "NOT AVAILABLE - $evidenceRelPath does not exist." -Tier 1
                Add-Omitted -RelPath $evidenceRelPath -Reason "not found"
            }
        }
    }

    Add-Section -Title "Claude completion report" -RelPath "(completion report)" `
        -Content "NOT AVAILABLE - the implementation completion report was communicated in the chat session and was not persisted to a file in this repository." -Tier 1

    if ($mode -eq "incremental") {
        # --- Tier 2: fixed auth context files not already covered by the
        # current diff - see $authContextAllowlist's header comment. -----
        $liveEmbeddedNormalized = [System.Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
        foreach ($c in $reviewedCandidates) { [void]$liveEmbeddedNormalized.Add((ConvertTo-NormalizedReviewPath $c)) }
        foreach ($contextPath in $authContextAllowlist) {
            if ($liveEmbeddedNormalized.Contains((ConvertTo-NormalizedReviewPath $contextPath))) { continue }
            $fullContextPath = Join-Path $RepoRoot $contextPath
            if (-not (Test-Path $fullContextPath -PathType Leaf)) {
                Add-Omitted -RelPath $contextPath -Reason "auth context file not found on disk - may have been renamed/removed"
                continue
            }
            $contextContent = Get-Content -Raw -Encoding utf8 -Path $fullContextPath
            $contextFence = Get-SafeFence -Content $contextContent
            Add-Section -Title "Context file (unchanged in this incremental range): $contextPath" -RelPath $contextPath `
                -Content "$contextFence$(Get-FenceLang $contextPath)`n$contextContent`n$contextFence" -Tier 2
            $reviewedCandidates.Add($contextPath)
            [void]$liveEmbeddedNormalized.Add((ConvertTo-NormalizedReviewPath $contextPath))
        }

        if (-not $ExcludeContextManifest) {
            # --- Tier 2: compact, Git-derived baseline evidence - commit
            # list and blob hashes prove what changed (and what didn't)
            # since the baseline WITHOUT re-embedding full file contents
            # for anything the baseline itself already covers. -----------
            $commitListRaw = ((& git -C $RepoRoot log --oneline "$baselineResolved..$toCommitResolved") | Out-String).Trim()
            if ([string]::IsNullOrWhiteSpace($commitListRaw)) { $commitListRaw = "(no commits - baseline and target are the same commit)" }

            $baselineSubject = ((& git -C $RepoRoot log -1 --format=%s $baselineResolved) | Out-String).Trim()
            $headSubject = ((& git -C $RepoRoot log -1 --format=%s $toCommitResolved) | Out-String).Trim()

            $blobHashLines = [System.Collections.Generic.List[string]]::new()
            foreach ($contextPath in ($authContextAllowlist | Sort-Object)) {
                $atBaseline = ((& git -C $RepoRoot rev-parse --verify --quiet "${baselineResolved}:${contextPath}") | Out-String).Trim()
                if ([string]::IsNullOrWhiteSpace($atBaseline)) { $atBaseline = "(did not exist at baseline)" }
                $atHead = ((& git -C $RepoRoot rev-parse --verify --quiet "${toCommitResolved}:${contextPath}") | Out-String).Trim()
                if ([string]::IsNullOrWhiteSpace($atHead)) { $atHead = "(does not exist at HEAD)" }
                $changedMarker = if ($atBaseline -eq $atHead) { "unchanged" } else { "CHANGED" }
                $blobHashLines.Add("$contextPath : baseline=$atBaseline head=$atHead ($changedMarker)")
            }

            $baselineEvidenceLines = @(
                "Repository root: $RepoRoot",
                "Baseline commit: $baselineResolved ($baselineSubject)",
                "Target/HEAD commit: $toCommitResolved ($headSubject)",
                "",
                "Commits in incremental scope (baseline..HEAD, oldest first shown by git log --oneline):",
                $commitListRaw,
                "",
                "Fixed auth-context file blob hashes (proves, via Git object hashes rather than prose, exactly which context files this incremental range did or did not touch):",
                ($blobHashLines -join "`n")
            ) -join "`n"
            Add-Section -Title "Baseline evidence (Git-derived)" -RelPath "(baseline evidence)" `
                -Content $baselineEvidenceLines -Tier 2

            # --- Tier 2: prior repair history - Git-derived (commit
            # messages), not free text - explains WHY the baseline itself
            # already contains what it contains, without re-embedding any
            # of that code. Commit messages in this repository already
            # document root cause + fix for each round (see `git log`
            # above this baseline), so this is literally that log, not a
            # hand-written summary. -----------------------------------
            $repairHistoryBaseRef = $null
            foreach ($candidate in $ProtectedBranches) {
                & git -C $RepoRoot rev-parse --verify --quiet $candidate *>$null
                if ($LASTEXITCODE -eq 0) { $repairHistoryBaseRef = $candidate; break }
            }
            if ($repairHistoryBaseRef) {
                $repairHistoryBase = ((& git -C $RepoRoot merge-base $baselineResolved $repairHistoryBaseRef) | Out-String).Trim()
                $repairHistoryRaw = ((& git -C $RepoRoot log --format="commit %H%n%B" "$repairHistoryBase..$baselineResolved") | Out-String).Trim()
                if ([string]::IsNullOrWhiteSpace($repairHistoryRaw)) { $repairHistoryRaw = "(baseline commit has no ancestry beyond $repairHistoryBaseRef - nothing to summarize)" }
                $repairHistoryFence = Get-SafeFence -Content $repairHistoryRaw
                Add-Section -Title "Repair history already covered by the baseline (commit messages, $repairHistoryBase..$baselineResolved)" `
                    -RelPath "(repair history)" -Content "$repairHistoryFence`n$repairHistoryRaw`n$repairHistoryFence" -Tier 2
            }

            # --- Tier 2: frontend-unchanged evidence - a compact manifest
            # with blob hashes, never full re-embedded content, unless the
            # incremental diff itself touched a frontend file (in which
            # case it is already Tier 1 via the normal diff-collection
            # loop above). ------------------------------------------------
            $frontendChangedInRange = ((& git -C $RepoRoot diff --name-only -M $baselineResolved -- frontend) | Out-String).Trim()
            $frontendTrackedFiles = @(& git -C $RepoRoot ls-files -- frontend) | Sort-Object
            $frontendManifestLines = [System.Collections.Generic.List[string]]::new()
            foreach ($fp in $frontendTrackedFiles) {
                $fpHash = ((& git -C $RepoRoot rev-parse --verify --quiet "${toCommitResolved}:${fp}") | Out-String).Trim()
                if ([string]::IsNullOrWhiteSpace($fpHash)) { $fpHash = "(not present at HEAD)" }
                $frontendManifestLines.Add("$fp : $fpHash")
            }
            $frontendChangeStatusLine = if ([string]::IsNullOrWhiteSpace($frontendChangedInRange)) {
                "No frontend files are touched by this incremental diff (baseline..HEAD, plus any staged/unstaged changes)."
            } else {
                "WARNING: the incremental diff DOES touch frontend files - they are embedded above via the normal diff-collection loop, not summarized here:`n$frontendChangedInRange"
            }
            $frontendEvidenceLines = @(
                $frontendChangeStatusLine,
                "",
                "Frontend quality evidence (lint/typecheck/build) is embedded in full via the quality-gate report section above - not duplicated here.",
                "",
                "Tracked frontend file manifest at HEAD ($($frontendTrackedFiles.Count) files, path : blob hash):",
                ($frontendManifestLines -join "`n")
            ) -join "`n"
            Add-Section -Title "Frontend unchanged-state evidence" -RelPath "(frontend evidence)" `
                -Content $frontendEvidenceLines -Tier 2
        }

        # ---------------------------------------------------------------
        # Changed-file completeness validation: every path `git diff
        # --name-status` reports for $diffRangeArg must correspond to a
        # Tier <= 2 section (added/modified/renamed-new-path), a deleted-
        # file entry, or a renamed-old-path entry. This is deliberately a
        # hard `throw` (never a partially-built, silently-incomplete
        # packet) - an incremental review that cannot prove it saw every
        # changed file is worse than no review, since a wrong "nothing
        # missing" packet would look identical to a genuinely complete one.
        # ---------------------------------------------------------------
        $completenessNameStatus = @(& git -C $RepoRoot diff --name-status -M @diffRangeArg)
        $embeddedForCompleteness = [System.Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
        foreach ($s in $sections) {
            if ($s.Tier -le 2 -and $s.Path) { [void]$embeddedForCompleteness.Add((ConvertTo-NormalizedReviewPath $s.Path)) }
        }
        foreach ($d in $deletedFiles) { [void]$embeddedForCompleteness.Add((ConvertTo-NormalizedReviewPath $d)) }
        foreach ($r in $renamedFiles) {
            [void]$embeddedForCompleteness.Add((ConvertTo-NormalizedReviewPath $r.OldPath))
            [void]$embeddedForCompleteness.Add((ConvertTo-NormalizedReviewPath $r.NewPath))
        }
        $missingFromManifest = [System.Collections.Generic.List[string]]::new()
        foreach ($line in $completenessNameStatus) {
            if ([string]::IsNullOrWhiteSpace($line)) { continue }
            $fields = $line -split "`t"
            $statusCode = $fields[0]
            $checkPath = if ($statusCode.StartsWith("R") -or $statusCode.StartsWith("C")) { $fields[2] } else { $fields[1] }
            $checkPathNorm = ConvertTo-NormalizedReviewPath ($checkPath -replace '\\', '/')
            if (Test-ExcludedRelativePath -RelativePath $checkPath) { continue }
            if (-not (Test-ReviewRelevantPath -RelNorm $checkPathNorm)) { continue }
            if (-not $embeddedForCompleteness.Contains($checkPathNorm)) {
                $missingFromManifest.Add("$statusCode`t$checkPath")
            }
        }
        if ($missingFromManifest.Count -gt 0) {
            throw "Incremental review packet is INCOMPLETE: the following file(s) changed in $baselineResolved..$toCommitResolved (plus working tree) but have no Tier<=2 section, deletion marker, or rename entry: $($missingFromManifest -join '; '). Packet generation refuses to produce a silently-incomplete review - fix Build-ReviewPacket's collection logic or this file's classification before retrying."
        }
    }

    # ---------------------------------------------------------------------------
    # Already-embedded dedup: ANY path currently embedded in $sections - not
    # just allowlisted evidence (reports/quality-gates-latest.md etc.), but
    # also governing documents (tasks/current/task.md, AGENTS.md, ...) and any
    # tracked/untracked file - must never also appear in the final omitted
    # list. The generic collection passes above only see one path at a time
    # and have no way to know, e.g., that a governing document was already
    # embedded via its own dedicated section before the tracked-file diff loop
    # encountered that same path again and rejected it as "not under a
    # reviewed directory" - this is what previously let a fully-reviewed
    # governing document still show up under "## Omitted files". Everything
    # this pass does NOT match - including this tooling's own self-referential
    # output (review-latest.md, codex-review-*.{md,txt,json}) - stays
    # correctly omitted.
    # ---------------------------------------------------------------------------
    Remove-AlreadyEmbeddedOmissions -Sections $sections -Omitted $omitted

    # --- Packet inclusion inventory: a compact, machine-readable manifest
    # of exactly HOW every changed/added/renamed/deleted tracked file was
    # represented (mode, tier, sizes, source hash) - never the source
    # content itself (that lives in the sections above). ------------------
    if ($inclusionInventory.Count -gt 0) {
        $inventoryLines = [System.Collections.Generic.List[string]]::new()
        $inventoryLines.Add("path | status | tier | mode | context_chars | full_chars | coverage | source_sha256_prefix")
        foreach ($entry in $inclusionInventory) {
            $shortHash = if ($entry.SourceHash) { $entry.SourceHash.Substring(0, [Math]::Min(12, $entry.SourceHash.Length)) } else { "" }
            $inventoryLines.Add("$($entry.Path) | $($entry.Status) | $($entry.Tier) | $($entry.Mode) | $($entry.ContextChars) | $($entry.FullChars) | $($entry.Coverage) | $shortHash")
        }
        Add-Section -Title "Packet inclusion inventory (per-file representation mode - never source content)" -RelPath "(inclusion inventory)" `
            -Content "$fence`n$(($inventoryLines) -join "`n")`n$fence" -Tier 3
    }

    # --- Self-contained-packet contract validation: every tooling-
    # authored note/title must never tell a filesystem-less reviewer to
    # consult content this packet does not embed. A hard `throw` here -
    # never a silently-shipped violation - mirrors the changed-file
    # completeness check above. -------------------------------------------
    $unsupportedRefHits = Test-PacketHasUnsupportedReference -Tooling_AuthoredText ($authoredNotes -join "`n")
    if ($unsupportedRefHits.Count -gt 0) {
        throw "Review packet contains unsupported working-tree/filesystem references in tooling-authored text: $($unsupportedRefHits -join ', '). The packet must be fully self-contained - fix the offending note/title before retrying."
    }

    return @{
        Mode = $mode
        NothingToReviewReason = $nothingToReviewReason
        DiffRangeArg = $diffRangeArg
        StatusShort = $statusShort
        DiffStat = $diffStat
        Sections = $sections
        Omitted = $omitted
        EmbeddedEvidence = $embeddedEvidence
        ReviewedCandidates = $reviewedCandidates
        Deleted = $deletedFiles
        Renamed = $renamedFiles
        MissingGoverningDocsCount = $missingGoverningDocs.Count
        GoverningDocsCount = $governingDocs.Count
        EffectiveTargetCommit = $effectiveTargetCommit
        TaskSpecificEvidenceGateEnabled = $TaskSpecificEvidenceGateEnabled
        InclusionInventory = $inclusionInventory
        AuthoredNotes = $authoredNotes
    }
}

# ===========================================================================
# -ValidateDiffCollection: exercises Build-ReviewPacket against a disposable
# Git repository under the OS temp directory. Never touches this repo's
# working tree, index, or branches - the only Git commands that ever run
# against $root elsewhere in this script are read-only status/diff/rev-parse
# calls, and this validation mode doesn't even reach that code path.
# ===========================================================================
if ($ValidateDiffCollection) {
    $failures = [System.Collections.Generic.List[string]]::new()

    # 13/14: Remove-AlreadyEmbeddedOmissions dedup, tested directly against
    # synthetic Sections/Omitted lists - independent of any real repo state,
    # so it exercises the exact backslash-vs-slash and casing-variant cases
    # the LOW finding's normalized-path requirement calls for.
    $dedupSections = [System.Collections.Generic.List[hashtable]]::new()
    $dedupSections.Add(@{ Path = "tasks/current/task.md"; Content = "embedded" })
    $dedupOmitted = [System.Collections.Generic.List[hashtable]]::new()
    $dedupOmitted.Add(@{ Path = "tasks\current\Task.md"; Reason = "not under a reviewed directory or a recognized root config/doc type" })
    $dedupOmitted.Add(@{ Path = "backend/tests/unit/test_rate_limit.py"; Reason = "dropped: packet exceeded the 1300000-character size budget" })
    Remove-AlreadyEmbeddedOmissions -Sections $dedupSections -Omitted $dedupOmitted
    if (@($dedupOmitted | Where-Object { (ConvertTo-NormalizedReviewPath $_.Path) -eq (ConvertTo-NormalizedReviewPath "tasks/current/task.md") }).Count -gt 0) {
        $failures.Add("Scenario 13: Remove-AlreadyEmbeddedOmissions did not dedup a backslash + casing variant of an already-embedded path.")
    }
    if (@($dedupOmitted | Where-Object { $_.Path -eq "backend/tests/unit/test_rate_limit.py" }).Count -ne 1) {
        $failures.Add("Scenario 14: Remove-AlreadyEmbeddedOmissions incorrectly removed a genuinely (non-embedded) omitted path.")
    }

    $tempRepo = Join-Path ([System.IO.Path]::GetTempPath()) ("review-packet-validation-" + [System.Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $tempRepo | Out-Null

    try {
        & git -C $tempRepo init -q -b main *>$null
        & git -C $tempRepo config user.email "review-validation@example.invalid"
        & git -C $tempRepo config user.name "Review Packet Validation"

        Set-Content -Path (Join-Path $tempRepo "unstaged.md") -Value "original unstaged`n" -NoNewline
        Set-Content -Path (Join-Path $tempRepo "staged.md") -Value "original staged`n" -NoNewline
        Set-Content -Path (Join-Path $tempRepo "mixed.md") -Value "original mixed`n" -NoNewline
        Set-Content -Path (Join-Path $tempRepo "to-delete.md") -Value "will be deleted`n" -NoNewline
        Set-Content -Path (Join-Path $tempRepo "old-name.md") -Value "will be renamed`n" -NoNewline
        Set-Content -Path (Join-Path $tempRepo "README.md") -Value "# base`n" -NoNewline
        & git -C $tempRepo add -A *>$null
        & git -C $tempRepo commit -q -m "base" *>$null

        # 1: unstaged-only tracked change.
        Set-Content -Path (Join-Path $tempRepo "unstaged.md") -Value "changed unstaged`n" -NoNewline

        # 2: staged-only tracked change.
        Set-Content -Path (Join-Path $tempRepo "staged.md") -Value "changed staged`n" -NoNewline
        & git -C $tempRepo add "staged.md" *>$null

        # 3: one file with both staged and unstaged layers.
        Set-Content -Path (Join-Path $tempRepo "mixed.md") -Value "staged layer`n" -NoNewline
        & git -C $tempRepo add "mixed.md" *>$null
        Set-Content -Path (Join-Path $tempRepo "mixed.md") -Value "staged layer`nfinal unstaged layer`n" -NoNewline

        # 4: staged new tracked file.
        Set-Content -Path (Join-Path $tempRepo "new-staged.md") -Value "brand new`n" -NoNewline
        & git -C $tempRepo add "new-staged.md" *>$null

        # 5: staged deletion.
        & git -C $tempRepo rm -q "to-delete.md" *>$null

        # 6: staged rename.
        & git -C $tempRepo mv "old-name.md" "new-name.md" *>$null

        # 7: relevant untracked file.
        Set-Content -Path (Join-Path $tempRepo "untracked.md") -Value "untracked content`n" -NoNewline

        $statusBefore = ((& git -C $tempRepo status --porcelain=v2) | Out-String)

        $packet = Build-ReviewPacket -RepoRoot $tempRepo -ProtectedBranches @("main")

        # 12: packet construction never mutates the target repo's Git index
        # or working tree.
        $statusAfter = ((& git -C $tempRepo status --porcelain=v2) | Out-String)
        if ($statusBefore -ne $statusAfter) {
            $failures.Add("git status changed after building the packet - the index or working tree was modified.")
        }

        if ($packet.Mode -ne "uncommitted") {
            $failures.Add("Expected 'uncommitted' review mode for a dirty tree, got '$($packet.Mode)'.")
        }

        $paths = @($packet.ReviewedCandidates)

        # 1
        if ($paths -notcontains "unstaged.md") { $failures.Add("Scenario 1: unstaged-only change (unstaged.md) was not included.") }
        # 2
        if ($paths -notcontains "staged.md") { $failures.Add("Scenario 2: staged-only change (staged.md) was not included.") }
        # 3
        $mixedCount = @($paths | Where-Object { $_ -eq "mixed.md" }).Count
        if ($mixedCount -ne 1) { $failures.Add("Scenario 3: mixed.md should appear exactly once in reviewed candidates, found $mixedCount.") }
        # mixed.md is a MODIFIED (not added) file, so per the diff-first
        # de-duplication policy its own per-file section is a short
        # "see combined diff above" note - the final working-tree
        # content proof now lives in the combined diff section instead
        # (Codex repair finding, MED-008 packet-optimization repair cycle).
        $mixedSection = $packet.Sections | Where-Object { $_.Path -eq "mixed.md" } | Select-Object -First 1
        if (-not $mixedSection) {
            $failures.Add("Scenario 3: mixed.md has no per-file section at all.")
        }
        $mixedDiffSection = $packet.Sections | Where-Object { $_.Path -eq "(git diff)" } | Select-Object -First 1
        if (-not $mixedDiffSection -or $mixedDiffSection.Content -notmatch [regex]::Escape("final unstaged layer")) {
            $failures.Add("Scenario 3: the combined diff section does not contain mixed.md's final working-tree content.")
        }
        # 4
        if ($paths -notcontains "new-staged.md") { $failures.Add("Scenario 4: staged new file (new-staged.md) was not included.") }
        # 5
        if (@($packet.Deleted) -notcontains "to-delete.md") { $failures.Add("Scenario 5: staged deletion (to-delete.md) was not represented as deleted.") }
        # 6
        $renameMatch = @($packet.Renamed | Where-Object { $_.OldPath -eq "old-name.md" -and $_.NewPath -eq "new-name.md" })
        if ($renameMatch.Count -eq 0) { $failures.Add("Scenario 6: staged rename (old-name.md -> new-name.md) was not represented.") }
        if ($paths -notcontains "new-name.md") { $failures.Add("Scenario 6: renamed file's new path (new-name.md) was not included as reviewed.") }
        # 7
        if ($paths -notcontains "untracked.md") { $failures.Add("Scenario 7: relevant untracked file (untracked.md) was not included.") }
        # 10
        $dupeGroups = @($paths | Group-Object | Where-Object { $_.Count -gt 1 })
        if ($dupeGroups.Count -gt 0) {
            $failures.Add("Scenario 10: duplicate reviewed-file entries: $(($dupeGroups | ForEach-Object { $_.Name }) -join ', ')")
        }
        # 11
        if ([string]::IsNullOrWhiteSpace($packet.DiffStat) -or $packet.DiffStat -notmatch "staged.md") {
            $failures.Add("Scenario 11: git diff --stat output does not reflect staged changes for the selected mode.")
        }

        # 8: settle everything into a commit, then add ONLY report-style
        # noise - must NOT switch back into uncommitted mode.
        & git -C $tempRepo add -A *>$null
        & git -C $tempRepo commit -q -m "settle disposable scenarios" *>$null
        New-Item -ItemType Directory -Path (Join-Path $tempRepo "reports") -Force | Out-Null
        Set-Content -Path (Join-Path $tempRepo "reports\generated.md") -Value "noise`n" -NoNewline

        $noisePacket = Build-ReviewPacket -RepoRoot $tempRepo -ProtectedBranches @("main")
        if ($noisePacket.Mode -eq "uncommitted") {
            $failures.Add("Scenario 8: generated reports/-only noise incorrectly triggered uncommitted mode.")
        }

        # 9: clean-tree committed-range fallback, exercised on a branch that
        # is genuinely ahead of a distinct base branch.
        Remove-Item -Recurse -Force (Join-Path $tempRepo "reports")
        & git -C $tempRepo branch -q base-for-range *>$null
        Set-Content -Path (Join-Path $tempRepo "ahead.md") -Value "ahead commit`n" -NoNewline
        & git -C $tempRepo add "ahead.md" *>$null
        & git -C $tempRepo commit -q -m "ahead of base" *>$null

        $rangePacket = Build-ReviewPacket -RepoRoot $tempRepo -ProtectedBranches @("base-for-range")
        if ($rangePacket.Mode -ne "clean-committed-range") {
            $failures.Add("Scenario 9: clean tree ahead of its base branch did not select the committed-range fallback (got '$($rangePacket.Mode)').")
        }
        if (@($rangePacket.ReviewedCandidates) -notcontains "ahead.md") {
            $failures.Add("Scenario 9: committed-range review did not include the committed file (ahead.md).")
        }

        # 15: Incremental happy path - a baseline commit, one commit after
        # it that changes a file, reviewed with -Incremental.
        $incrementalBaseline = ((& git -C $tempRepo rev-parse HEAD) | Out-String).Trim()
        Set-Content -Path (Join-Path $tempRepo "incr-changed.md") -Value "incremental change`n" -NoNewline
        & git -C $tempRepo add "incr-changed.md" *>$null
        & git -C $tempRepo commit -q -m "incremental repair commit" *>$null
        $incrementalHead = ((& git -C $tempRepo rev-parse HEAD) | Out-String).Trim()

        $incrementalPacket = Build-ReviewPacket -RepoRoot $tempRepo -Incremental -BaselineCommit $incrementalBaseline
        if ($incrementalPacket.Mode -ne "incremental") {
            $failures.Add("Scenario 15: -Incremental did not select incremental mode (got '$($incrementalPacket.Mode)').")
        }
        $incrChangedSection = $incrementalPacket.Sections | Where-Object { $_.Path -eq "incr-changed.md" } | Select-Object -First 1
        if (-not $incrChangedSection) {
            $failures.Add("Scenario 15: incremental review did not embed the file changed since baseline (incr-changed.md).")
        } elseif ($incrChangedSection.Tier -ne 1) {
            $failures.Add("Scenario 15: incremental review embedded the changed file at Tier $($incrChangedSection.Tier), expected Tier 1 (never droppable).")
        }
        $headerSection = $incrementalPacket.Sections | Where-Object { $_.Path -eq "(review mode header)" } | Select-Object -First 1
        if (-not $headerSection -or $headerSection.Content -notmatch [regex]::Escape($incrementalBaseline)) {
            $failures.Add("Scenario 15: incremental review-mode header does not state the baseline commit.")
        }

        # 16: baseline not an ancestor of the target - a sibling branch's
        # commit used as baseline against main's HEAD must be refused.
        & git -C $tempRepo checkout -q -b sibling-branch $incrementalBaseline *>$null
        Set-Content -Path (Join-Path $tempRepo "sibling-only.md") -Value "sibling`n" -NoNewline
        & git -C $tempRepo add "sibling-only.md" *>$null
        & git -C $tempRepo commit -q -m "sibling commit" *>$null
        $siblingCommit = ((& git -C $tempRepo rev-parse HEAD) | Out-String).Trim()
        & git -C $tempRepo checkout -q main *>$null
        & git -C $tempRepo branch -q -D sibling-branch *>$null

        $notAncestorThrew = $false
        try {
            Build-ReviewPacket -RepoRoot $tempRepo -Incremental -BaselineCommit $siblingCommit -ToCommit $incrementalHead | Out-Null
        } catch {
            $notAncestorThrew = $true
        }
        if (-not $notAncestorThrew) {
            $failures.Add("Scenario 16: -Incremental did not reject a baseline commit that is not an ancestor of the target.")
        }

        # 17: invalid/unresolvable baseline commit hash must be refused.
        $invalidHashThrew = $false
        try {
            Build-ReviewPacket -RepoRoot $tempRepo -Incremental -BaselineCommit "0000000000000000000000000000000000000000" | Out-Null
        } catch {
            $invalidHashThrew = $true
        }
        if (-not $invalidHashThrew) {
            $failures.Add("Scenario 17: -Incremental did not reject an unresolvable -BaselineCommit hash.")
        }

        # 18: an explicit -ToCommit that does not match actual current
        # HEAD must be refused, never silently reviewed against the wrong
        # target.
        $headMismatchThrew = $false
        try {
            Build-ReviewPacket -RepoRoot $tempRepo -Incremental -BaselineCommit $incrementalBaseline -ToCommit $incrementalBaseline | Out-Null
        } catch {
            $headMismatchThrew = $true
        }
        if (-not $headMismatchThrew) {
            $failures.Add("Scenario 18: -Incremental did not reject a -ToCommit that does not match actual current HEAD.")
        }

        # 19/20/21: MED-008 repair cycle (Codex tooling finding) - a file
        # under a top-level directory NOT in the original allowlist
        # (docs/), and a root-level `.env.<name>.example` template file,
        # must both be recognized as Tier 1 full-content review evidence,
        # never silently routed to "Omitted files". The real `.env` (no
        # `.example` suffix) must stay excluded regardless.
        New-Item -ItemType Directory -Path (Join-Path $tempRepo "docs") -Force | Out-Null
        Set-Content -Path (Join-Path $tempRepo "docs/new-guide.md") -Value "docs guide content`n" -NoNewline
        Set-Content -Path (Join-Path $tempRepo ".env.some-environment.example") -Value "EXAMPLE_VAR=SET_ME`n" -NoNewline
        Set-Content -Path (Join-Path $tempRepo ".env") -Value "REAL_SECRET=do-not-embed-me`n" -NoNewline

        $dotfilePacket = Build-ReviewPacket -RepoRoot $tempRepo -ProtectedBranches @("main")
        $dotfilePaths = @($dotfilePacket.ReviewedCandidates)

        # 19: a file under a NEW top-level directory not previously in
        # the allowlist is included as a full-content section, Tier 1.
        if ($dotfilePaths -notcontains "docs/new-guide.md") {
            $failures.Add("Scenario 19: docs/new-guide.md (new top-level directory) was not included as reviewed.")
        }
        $docsSection = $dotfilePacket.Sections | Where-Object { $_.Path -eq "docs/new-guide.md" } | Select-Object -First 1
        if (-not $docsSection) {
            $failures.Add("Scenario 19: docs/new-guide.md has no full-content section in the packet.")
        } elseif ($docsSection.Content -notmatch [regex]::Escape("docs guide content")) {
            $failures.Add("Scenario 19: docs/new-guide.md section content does not match the source file.")
        }

        # 20: a root-level `.env.<name>.example` template is included by
        # pattern, not only the exact `.env.example` name.
        if ($dotfilePaths -notcontains ".env.some-environment.example") {
            $failures.Add("Scenario 20: .env.some-environment.example (dotenv example pattern) was not included as reviewed.")
        }
        $envExampleSection = $dotfilePacket.Sections | Where-Object { $_.Path -eq ".env.some-environment.example" } | Select-Object -First 1
        if (-not $envExampleSection) {
            $failures.Add("Scenario 20: .env.some-environment.example has no full-content section in the packet.")
        } elseif ($envExampleSection.Content -notmatch [regex]::Escape("EXAMPLE_VAR=SET_ME")) {
            $failures.Add("Scenario 20: .env.some-environment.example section content does not match the source file.")
        }

        # 21: the real, secret-bearing `.env` (no `.example` suffix) stays
        # excluded - this fix must never widen the allowlist to cover it.
        if ($dotfilePaths -contains ".env") {
            $failures.Add("Scenario 21: the real .env file was incorrectly included as reviewed - it must always stay excluded.")
        }

        # 22: a file containing its OWN triple-backtick fenced code block
        # (exactly the docs/internal-testing.md shape that motivated this
        # fix) must be embedded in full, never truncated at the first
        # internal fence - Get-SafeFence must pick a longer wrapper.
        $selfFencedContent = "# Guide`n`nRun it:`n`n``````bash`necho hello`n``````n`nThis line comes AFTER the internal fence and must still be present."
        Set-Content -Path (Join-Path $tempRepo "docs/self-fenced.md") -Value $selfFencedContent -NoNewline
        $selfFencedPacket = Build-ReviewPacket -RepoRoot $tempRepo -ProtectedBranches @("main")
        $selfFencedSection = $selfFencedPacket.Sections | Where-Object { $_.Path -eq "docs/self-fenced.md" } | Select-Object -First 1
        if (-not $selfFencedSection) {
            $failures.Add("Scenario 22: docs/self-fenced.md has no section in the packet at all.")
        } elseif ($selfFencedSection.Content -notmatch [regex]::Escape("This line comes AFTER the internal fence and must still be present.")) {
            $failures.Add("Scenario 22: content after the file's own internal triple-backtick fence was truncated - Get-SafeFence did not widen the wrapping fence.")
        }

        # ---------------------------------------------------------------
        # 23-28: task-scoped MED-008 evidence gating (Codex repair finding:
        # the gate previously ran unconditionally for every review). These
        # scenarios exercise Resolve-TaskContext and Get-Med008EvidenceGateFailures
        # directly, plus Build-ReviewPacket's -TaskSpecificEvidenceGateEnabled
        # switch, to prove the gate activates ONLY for a resolved MED-008
        # task and never merely because a reports/ directory, stale report,
        # or packet text happens to mention MED-008.
        # ---------------------------------------------------------------

        # 23 (Scenario F): unknown/generic branch, no tasks/current/task.md,
        # no explicit -TaskId -> generic fallback, gate disabled.
        & git -C $tempRepo checkout -q -b "chore/unrelated-cleanup" *>$null
        $genericContext = Resolve-TaskContext -RepoRoot $tempRepo -ExplicitTaskId $null
        if ($null -ne $genericContext.ResolvedTaskId) {
            $failures.Add("Scenario 23 (F): an unrecognized branch with no task.md and no explicit -TaskId resolved to a non-null task ID ('$($genericContext.ResolvedTaskId)').")
        }
        if ($genericContext.DetectionSource -ne "generic-fallback") {
            $failures.Add("Scenario 23 (F): expected detection source 'generic-fallback', got '$($genericContext.DetectionSource)'.")
        }
        if ($genericContext.GateEnabled) {
            $failures.Add("Scenario 23 (F): the MED-008 evidence gate was incorrectly enabled for an unknown/generic task.")
        }

        # 24 (Scenario A): a MED-009 branch (prefix match) with NO MED-008
        # evidence reports present must resolve via branch-name-prefix and
        # must not fail to build a packet.
        & git -C $tempRepo checkout -q -b "feature/med-009-some-other-task" *>$null
        $med009Context = Resolve-TaskContext -RepoRoot $tempRepo -ExplicitTaskId $null
        if ($med009Context.ResolvedTaskId -ne "MED-009") {
            $failures.Add("Scenario 24 (A): branch feature/med-009-... did not resolve to task ID MED-009 (got '$($med009Context.ResolvedTaskId)').")
        }
        if ($med009Context.DetectionSource -ne "branch-name-prefix") {
            $failures.Add("Scenario 24 (A): expected detection source 'branch-name-prefix', got '$($med009Context.DetectionSource)'.")
        }
        if ($med009Context.GateEnabled) {
            $failures.Add("Scenario 24 (A): the MED-008 evidence gate was incorrectly enabled for a MED-009 branch.")
        }
        $med009Threw = $false
        $med009Packet = $null
        try {
            $med009Packet = Build-ReviewPacket -RepoRoot $tempRepo -ProtectedBranches @("main") -TaskSpecificEvidenceGateEnabled $med009Context.GateEnabled
        } catch {
            $med009Threw = $true
        }
        if ($med009Threw -or -not $med009Packet) {
            $failures.Add("Scenario 24 (A): building a packet for a MED-009 branch with no MED-008 reports unexpectedly failed.")
        }

        # 25 (Scenario B): the same MED-009 branch, but with STALE MED-008
        # evidence present under reports/ - must still not be required,
        # checked for freshness, or block packet construction, and must not
        # be embedded.
        $med008EvidenceRelDir = "reports\feature-med-008-internal-test-environment-e2e-stabilization"
        New-Item -ItemType Directory -Path (Join-Path $tempRepo $med008EvidenceRelDir) -Force | Out-Null
        $staleSummary = @'
## Machine-readable summary

```
evidence_type: smoke
git_commit: 0000000000000000000000000000000000000000
overall_result: PASS
steps_total: 1
steps_passed: 1
steps_failed: 0
```
'@
        Set-Content -Path (Join-Path $tempRepo "$med008EvidenceRelDir\smoke-validation.md") -Value $staleSummary -NoNewline
        $med009StaleThrew = $false
        $med009StalePacket = $null
        try {
            $med009StalePacket = Build-ReviewPacket -RepoRoot $tempRepo -ProtectedBranches @("main") -TaskSpecificEvidenceGateEnabled $false
        } catch {
            $med009StaleThrew = $true
        }
        if ($med009StaleThrew -or -not $med009StalePacket) {
            $failures.Add("Scenario 25 (B): stale MED-008 evidence present on a MED-009 branch incorrectly blocked/threw during packet construction.")
        }
        if (@($med009StalePacket.EmbeddedEvidence | Where-Object { $_.Path -like "*smoke-validation.md*" }).Count -gt 0) {
            $failures.Add("Scenario 25 (B): stale MED-008 evidence was incorrectly embedded even though the task-specific gate is disabled.")
        }

        # 26 (Scenario C): explicit -TaskId MED-008 with reports missing ->
        # gate must fail (non-empty failures) before Codex would ever be
        # invoked.
        Remove-Item -Recurse -Force (Join-Path $tempRepo $med008EvidenceRelDir) -ErrorAction SilentlyContinue
        $explicitMed008Context = Resolve-TaskContext -RepoRoot $tempRepo -ExplicitTaskId "MED-008"
        if (-not $explicitMed008Context.GateEnabled -or $explicitMed008Context.DetectionSource -ne "explicit-parameter") {
            $failures.Add("Scenario 26 (C): explicit -TaskId MED-008 did not resolve with the gate enabled via 'explicit-parameter' (got source '$($explicitMed008Context.DetectionSource)', enabled=$($explicitMed008Context.GateEnabled)).")
        }
        $missingReportsHead = ((& git -C $tempRepo rev-parse HEAD) | Out-String).Trim()
        $missingFailures = Get-Med008EvidenceGateFailures -RepoRoot $tempRepo -EffectiveTargetCommit $missingReportsHead
        if ($missingFailures.Count -eq 0) {
            $failures.Add("Scenario 26 (C): Get-Med008EvidenceGateFailures reported no failures even though all 5 MED-008 reports are missing.")
        }

        # 27 (Scenario D): explicit -TaskId MED-008 with all 5 reports fresh
        # (PASS, matching commit) -> gate PASS (no failures).
        New-Item -ItemType Directory -Path (Join-Path $tempRepo $med008EvidenceRelDir) -Force | Out-Null
        $freshTargetCommit = $missingReportsHead
        $freshFiles = @("smoke-validation.md", "backup-restore-validation.md", "runtime-validation.md", "acceptance-summary.md")
        foreach ($freshFile in $freshFiles) {
            $freshSummaryTemplate = @'
## Machine-readable summary

```
evidence_type: fresh
git_commit: GIT_COMMIT_PLACEHOLDER
overall_result: PASS
task_id: MED-008
```
'@
            $freshSummary = $freshSummaryTemplate.Replace("GIT_COMMIT_PLACEHOLDER", $freshTargetCommit)
            Set-Content -Path (Join-Path $tempRepo "$med008EvidenceRelDir\$freshFile") -Value $freshSummary -NoNewline
        }
        # playwright-validation.md needs every required field PASS (MED-008
        # repair cycle, Codex finding) - a generic "overall_result: PASS"
        # alone is no longer sufficient for this specific report, by design.
        $freshPlaywrightLines = [System.Collections.Generic.List[string]]::new()
        $freshPlaywrightLines.Add("## Machine-readable summary")
        $freshPlaywrightLines.Add("")
        $freshPlaywrightLines.Add('```')
        $freshPlaywrightLines.Add("evidence_type: playwright")
        $freshPlaywrightLines.Add("git_commit: $freshTargetCommit")
        $freshPlaywrightLines.Add("task_id: MED-008")
        $freshPlaywrightLines.Add("run_id: scenario27-run-id")
        $freshPlaywrightLines.Add("json_freshness_result: PASS")
        $freshPlaywrightLines.Add("json_parse_result: PASS")
        $freshPlaywrightLines.Add("playwright_exit_code: 0")
        $freshPlaywrightLines.Add("tests_interrupted: 0")
        foreach ($reqField in $Med008RequiredPlaywrightFields) { $freshPlaywrightLines.Add("${reqField}: PASS") }
        $freshPlaywrightLines.Add("required_fields_total: $($Med008RequiredPlaywrightFields.Count)")
        $freshPlaywrightLines.Add("required_fields_passed: $($Med008RequiredPlaywrightFields.Count)")
        $freshPlaywrightLines.Add("required_fields_failed: 0")
        $freshPlaywrightLines.Add("required_fields_not_run: 0")
        $freshPlaywrightLines.Add("missing_required_fields: ")
        $freshPlaywrightLines.Add("failed_required_fields: ")
        $freshPlaywrightLines.Add("overall_result: PASS")
        $freshPlaywrightLines.Add('```')
        Set-Content -Path (Join-Path $tempRepo "$med008EvidenceRelDir\playwright-validation.md") -Value ($freshPlaywrightLines -join "`n") -NoNewline
        $freshFailures = Get-Med008EvidenceGateFailures -RepoRoot $tempRepo -EffectiveTargetCommit $freshTargetCommit
        if ($freshFailures.Count -ne 0) {
            $failures.Add("Scenario 27 (D): Get-Med008EvidenceGateFailures reported failures for all-fresh, all-PASS, commit-matched MED-008 reports: $($freshFailures -join '; ')")
        }

        # 28 (Scenario E): an explicit -TaskId that conflicts with
        # tasks/current/task.md's own Task ID must fail safely (throw)
        # rather than silently picking one of the two.
        New-Item -ItemType Directory -Path (Join-Path $tempRepo "tasks\current") -Force | Out-Null
        $conflictTaskMd = @'
# Some task

## 1. Task ID

MED-008

## 2. Title

Some task
'@
        Set-Content -Path (Join-Path $tempRepo "tasks\current\task.md") -Value $conflictTaskMd -NoNewline
        $conflictThrew = $false
        try {
            Resolve-TaskContext -RepoRoot $tempRepo -ExplicitTaskId "MED-009" | Out-Null
        } catch {
            $conflictThrew = $true
        }
        if (-not $conflictThrew) {
            $failures.Add("Scenario 28 (E): conflicting explicit -TaskId 'MED-009' vs tasks/current/task.md's 'MED-008' did not fail safely.")
        }
        $taskMdContext = Resolve-TaskContext -RepoRoot $tempRepo -ExplicitTaskId $null
        if ($taskMdContext.ResolvedTaskId -ne "MED-008" -or $taskMdContext.DetectionSource -ne "tasks/current/task.md") {
            $failures.Add("Scenario 28 (E): with no explicit -TaskId, tasks/current/task.md's Task ID (MED-008) was not honored as the resolution source (got '$($taskMdContext.ResolvedTaskId)' via '$($taskMdContext.DetectionSource)').")
        }

        # ---------------------------------------------------------------
        # 29-32: packet-size duplication regression (Codex repair finding,
        # MED-008 packet-optimization repair cycle) - a MODIFIED tracked
        # file must never be embedded both as a full unified diff AND a
        # second full-current-content dump; an ADDED file (excluded from
        # the combined diff by design) must still always get full
        # content; a modified reports/ file must never leak into the
        # combined diff; and the soft packet budget itself must never be
        # silently raised as a substitute for real de-duplication.
        # ---------------------------------------------------------------
        & git -C $tempRepo checkout -q main *>$null

        # 29 (Scenario A/F): a large MODIFIED tracked file, changed in
        # only one place, must be represented ONLY via the combined diff
        # section - never a second full-content dump. This duplication
        # (present for every non-added modified/renamed file, not just
        # this script itself) was, by a wide margin, the single largest
        # contributor to packet size on a long-lived Incremental branch.
        New-Item -ItemType Directory -Path (Join-Path $tempRepo ".ai-workflow") -Force | Out-Null
        $largeFileLines = 1..400 | ForEach-Object { "line $_ of a large tracked file" }
        Set-Content -Path (Join-Path $tempRepo ".ai-workflow/large-tracked-file.ps1") -Value ($largeFileLines -join "`n") -NoNewline
        & git -C $tempRepo add ".ai-workflow/large-tracked-file.ps1" *>$null
        & git -C $tempRepo commit -q -m "add large tracked file" *>$null
        $largeFileLinesModified = $largeFileLines.Clone()
        $largeFileLinesModified[200] = "CHANGED MARKER line 201 of a large tracked file"
        Set-Content -Path (Join-Path $tempRepo ".ai-workflow/large-tracked-file.ps1") -Value ($largeFileLinesModified -join "`n") -NoNewline

        $largeFilePacket = Build-ReviewPacket -RepoRoot $tempRepo -ProtectedBranches @("main")
        $largeFileSection = $largeFilePacket.Sections | Where-Object { $_.Path -eq ".ai-workflow/large-tracked-file.ps1" } | Select-Object -First 1
        if (-not $largeFileSection) {
            $failures.Add("Scenario 29 (A): .ai-workflow/large-tracked-file.ps1 (modified) has no per-file section at all.")
        } elseif ($largeFileSection.Title -notmatch "diff-plus-context") {
            $failures.Add("Scenario 29 (A): .ai-workflow/large-tracked-file.ps1 (400 lines, single-line change) should use diff-plus-context mode, got title '$($largeFileSection.Title)'.")
        } elseif ($largeFileSection.Content.Length -ge 2000) {
            $failures.Add("Scenario 29 (A): .ai-workflow/large-tracked-file.ps1's per-file section is $($largeFileSection.Content.Length) chars - looks like a full-content duplicate, not a bounded line-range excerpt.")
        } elseif ($largeFileSection.Content -notmatch "current lines \d+-\d+ of 400") {
            $failures.Add("Scenario 29 (A): .ai-workflow/large-tracked-file.ps1's excerpt does not report a current line-range covering the change.")
        } elseif ($largeFileSection.Content -match "line 1 of a large tracked file") {
            $failures.Add("Scenario 29 (A): .ai-workflow/large-tracked-file.ps1's excerpt embeds the far-away start of the file - window is not bounded.")
        } elseif ($largeFileSection.Content -match "working tree") {
            $failures.Add("Scenario 29 (A): .ai-workflow/large-tracked-file.ps1's excerpt still references the working tree - packet must be self-contained.")
        }
        $largeFileDiffSection = $largeFilePacket.Sections | Where-Object { $_.Path -eq "(git diff)" } | Select-Object -First 1
        if (-not $largeFileDiffSection -or $largeFileDiffSection.Content -notmatch [regex]::Escape("CHANGED MARKER line 201")) {
            $failures.Add("Scenario 29 (A): the actual change to .ai-workflow/large-tracked-file.ps1 is not visible in the combined diff section.")
        }

        # 30 (Scenario B): a wholly-ADDED file must still always get full
        # content - the diff-first de-duplication policy above must never
        # be widened to also downgrade added files (they are excluded
        # from the combined diff by design, so full content here is the
        # ONLY place their content is reviewable).
        $addedLargeLines = 1..300 | ForEach-Object { "added line $_" }
        Set-Content -Path (Join-Path $tempRepo "added-large-file.md") -Value ($addedLargeLines -join "`n") -NoNewline
        $addedFilePacket = Build-ReviewPacket -RepoRoot $tempRepo -ProtectedBranches @("main")
        $addedFileSection = $addedFilePacket.Sections | Where-Object { $_.Path -eq "added-large-file.md" } | Select-Object -First 1
        if (-not $addedFileSection) {
            $failures.Add("Scenario 30 (B): added-large-file.md (wholly-added) has no per-file section.")
        } elseif ($addedFileSection.Content -notmatch [regex]::Escape("added line 150")) {
            $failures.Add("Scenario 30 (B): added-large-file.md's full content is missing/truncated - added files must always get full content, never diff-only.")
        }
        Remove-Item -Path (Join-Path $tempRepo "added-large-file.md") -ErrorAction SilentlyContinue

        # 31 (Scenario G): a modified reports/ file must never leak into
        # the combined diff section (it may already be separately,
        # compactly embedded as allowlisted evidence elsewhere - a raw
        # diff dump of it here would be pure duplication).
        Set-Content -Path (Join-Path $tempRepo "README.md") -Value "# base`nupdated`n" -NoNewline
        New-Item -ItemType Directory -Path (Join-Path $tempRepo "reports") -Force | Out-Null
        Set-Content -Path (Join-Path $tempRepo "reports\generated-evidence.md") -Value "UNIQUE_REPORTS_MARKER_V1`n" -NoNewline
        & git -C $tempRepo add -A *>$null
        & git -C $tempRepo commit -q -m "settle before reports diff scenario" *>$null
        Set-Content -Path (Join-Path $tempRepo "README.md") -Value "# base`nupdated again (keeps uncommitted mode active)`n" -NoNewline
        Set-Content -Path (Join-Path $tempRepo "reports\generated-evidence.md") -Value "UNIQUE_REPORTS_MARKER_V2 (changed)`n" -NoNewline

        $reportsPacket = Build-ReviewPacket -RepoRoot $tempRepo -ProtectedBranches @("main")
        if ($reportsPacket.Mode -ne "uncommitted") {
            $failures.Add("Scenario 31 (G): expected 'uncommitted' mode with a real non-reports change present, got '$($reportsPacket.Mode)'.")
        }
        $reportsDiffSection = $reportsPacket.Sections | Where-Object { $_.Path -eq "(git diff)" } | Select-Object -First 1
        if ($reportsDiffSection -and $reportsDiffSection.Content -match "UNIQUE_REPORTS_MARKER_V2") {
            $failures.Add("Scenario 31 (G): a modified reports/ file's content leaked into the combined diff section - reports/ must be excluded from it.")
        }

        # 32 (Scenario H): the soft packet budget itself must never be
        # silently raised as a substitute for real de-duplication.
        # $MaxPacketChars itself is assigned later in the main script body
        # (after this validation block, which exits before reaching it),
        # so it is not yet in scope here - read the script's own source
        # text directly to confirm the budget constant itself was never
        # silently raised.
        $ownSourceText = Get-Content -Raw -Encoding utf8 -LiteralPath $PSCommandPath
        if ($ownSourceText -notmatch '\$MaxPacketChars\s*=\s*950000\b') {
            $failures.Add("Scenario 32 (H): `$MaxPacketChars no longer matches the documented 950000 value in the script source - the budget must never be raised to work around a too-large packet.")
        }

        # ---------------------------------------------------------------
        # 33-40: self-contained modified-file packet representation
        # (MED-008 repair cycle, Codex finding: the packet previously told
        # a filesystem-less reviewer to consult "the working tree" for
        # modified files - these scenarios prove the replacement
        # diff-plus-context/full-fallback excerpt strategy is genuinely
        # self-contained, covers every changed line, and never references
        # unavailable content).
        # ---------------------------------------------------------------
        & git -C $tempRepo checkout -q main *>$null

        # 33: modified Python file - changed function, combined diff
        # present, bounded excerpt covers the change, no working-tree note.
        New-Item -ItemType Directory -Path (Join-Path $tempRepo "backend") -Force | Out-Null
        $pyLines = @("def helper():", "    return 1", "") + (1..350 | ForEach-Object { "# filler line $_" }) + @("", "def changed_function():", "    return 2", "")
        Set-Content -Path (Join-Path $tempRepo "backend/sample.py") -Value ($pyLines -join "`n") -NoNewline
        & git -C $tempRepo add "backend/sample.py" *>$null
        & git -C $tempRepo commit -q -m "add sample.py" *>$null
        $pyLinesModified = $pyLines.Clone()
        $changedIdx = [array]::IndexOf($pyLinesModified, "    return 2")
        $pyLinesModified[$changedIdx] = "    return 999  # CHANGED"
        Set-Content -Path (Join-Path $tempRepo "backend/sample.py") -Value ($pyLinesModified -join "`n") -NoNewline
        $pyPacket = Build-ReviewPacket -RepoRoot $tempRepo -ProtectedBranches @("main")
        $pySection = $pyPacket.Sections | Where-Object { $_.Path -eq "backend/sample.py" } | Select-Object -First 1
        if (-not $pySection) {
            $failures.Add("Scenario 33: backend/sample.py has no per-file section.")
        } else {
            if ($pySection.Content -notmatch "current lines \d+-\d+ of") { $failures.Add("Scenario 33: excerpt does not report a line-range covering the changed Python line.") }
            if ($pySection.Content -match "def helper") { $failures.Add("Scenario 33: excerpt embeds unrelated far-away content - window is not bounded.") }
            if ($pySection.Content -match "working tree|available locally") { $failures.Add("Scenario 33: excerpt references unavailable working-tree content.") }
        }
        $pyDiffSection = $pyPacket.Sections | Where-Object { $_.Path -eq "(git diff)" } | Select-Object -First 1
        if (-not $pyDiffSection -or $pyDiffSection.Content -notmatch [regex]::Escape("return 999")) {
            $failures.Add("Scenario 33: combined diff does not show the Python change.")
        }

        # 34: modified PowerShell file - changed function/param block,
        # AST-blind but line-window extraction still covers the change.
        & git -C $tempRepo checkout -q main *>$null
        $ps1Lines = @("param(", "    [string]`$Name", ")", "", "function Get-Sample {") + (1..350 | ForEach-Object { "    # filler line $_" }) + @("    return `$Name", "}", "")
        Set-Content -Path (Join-Path $tempRepo ".ai-workflow/sample.ps1") -Value ($ps1Lines -join "`n") -NoNewline
        & git -C $tempRepo add ".ai-workflow/sample.ps1" *>$null
        & git -C $tempRepo commit -q -m "add sample.ps1" *>$null
        $ps1LinesModified = $ps1Lines.Clone()
        $ps1ChangedIdx = [array]::IndexOf($ps1LinesModified, "    return `$Name")
        $ps1LinesModified[$ps1ChangedIdx] = "    return `$Name.ToUpperInvariant()  # CHANGED"
        Set-Content -Path (Join-Path $tempRepo ".ai-workflow/sample.ps1") -Value ($ps1LinesModified -join "`n") -NoNewline
        $ps1Packet = Build-ReviewPacket -RepoRoot $tempRepo -ProtectedBranches @("main")
        $ps1Section = $ps1Packet.Sections | Where-Object { $_.Path -eq ".ai-workflow/sample.ps1" } | Select-Object -First 1
        if (-not $ps1Section) {
            $failures.Add("Scenario 34: .ai-workflow/sample.ps1 has no per-file section.")
        } else {
            if ($ps1Section.Content -notmatch "current lines \d+-\d+ of") { $failures.Add("Scenario 34: excerpt does not report a line-range covering the changed PowerShell line.") }
            if ($ps1Section.Content -match "working tree|available locally") { $failures.Add("Scenario 34: excerpt references unavailable working-tree content.") }
        }

        # 35: modified TypeScript file - changed helper/test block, no full
        # duplicate for a large file.
        & git -C $tempRepo checkout -q main *>$null
        New-Item -ItemType Directory -Path (Join-Path $tempRepo "frontend") -Force | Out-Null
        $tsLines = @("export function original() {", "  return 1;", "}") + (1..350 | ForEach-Object { "// filler line $_" }) + @("", "export function changedHelper() {", "  return 2;", "}")
        Set-Content -Path (Join-Path $tempRepo "frontend/sample.ts") -Value ($tsLines -join "`n") -NoNewline
        & git -C $tempRepo add "frontend/sample.ts" *>$null
        & git -C $tempRepo commit -q -m "add sample.ts" *>$null
        $tsLinesModified = $tsLines.Clone()
        $tsChangedIdx = [array]::IndexOf($tsLinesModified, "  return 2;")
        $tsLinesModified[$tsChangedIdx] = "  return 999; // CHANGED"
        Set-Content -Path (Join-Path $tempRepo "frontend/sample.ts") -Value ($tsLinesModified -join "`n") -NoNewline
        $tsPacket = Build-ReviewPacket -RepoRoot $tempRepo -ProtectedBranches @("main")
        $tsSection = $tsPacket.Sections | Where-Object { $_.Path -eq "frontend/sample.ts" } | Select-Object -First 1
        if (-not $tsSection) {
            $failures.Add("Scenario 35: frontend/sample.ts has no per-file section.")
        } else {
            if ($tsSection.Content -notmatch "current lines \d+-\d+ of") { $failures.Add("Scenario 35: excerpt does not report a line-range covering the changed TypeScript line.") }
            if ($tsSection.Content -match "export function original") { $failures.Add("Scenario 35: excerpt embeds a full duplicate of the file instead of a bounded line-range reference.") }
        }

        # 36: parser-failure/small-file fallback - Get-SelfContainedFileExcerpt
        # falls back to "full-fallback" mode (never an unrepresented gap)
        # when a file is at/below the full-embed threshold.
        $smallExcerpt = Get-SelfContainedFileExcerpt -RepoRoot $tempRepo -DiffRangeArg @("HEAD") -RelPath "README.md" -FullPath (Join-Path $tempRepo "README.md")
        if ($smallExcerpt.Mode -ne "full-fallback") {
            $failures.Add("Scenario 36: a small file did not fall back to 'full-fallback' mode (got '$($smallExcerpt.Mode)').")
        }

        # 37: packet prompt contract - states no filesystem access and
        # contains no conflicting external-file instruction.
        $promptTemplateText = Get-Content -Raw -Encoding utf8 -Path (Join-Path $root ".ai-workflow\prompts\review.md")
        if ($promptTemplateText -notmatch "no filesystem access") {
            $failures.Add("Scenario 37: review prompt no longer states 'no filesystem access'.")
        }
        if ($promptTemplateText -match "full contents of new/changed files") {
            $failures.Add("Scenario 37: review prompt still claims full contents of ALL changed files are embedded, which the packet does not guarantee for large modified files.")
        }

        # 38: packet budget - a real Incremental packet built against THIS
        # repository's actual current HEAD (not the disposable temp repo,
        # and never a stale on-disk packet file left over from a previous
        # commit) must stay under the 950000 soft budget after
        # self-contained excerpts replace the old "see diff above" note.
        $realHeadForBudget = ((& git -C $root rev-parse HEAD) | Out-String).Trim()
        try {
            $realPacket = Build-ReviewPacket -RepoRoot $root -Incremental -BaselineCommit $realHeadForBudget -ToCommit $realHeadForBudget -TaskSpecificEvidenceGateEnabled $false
            $realPacketChars = ($realPacket.Sections | ForEach-Object { $_.Content.Length } | Measure-Object -Sum).Sum
            if ($realPacketChars -ge 950000) {
                $failures.Add("Scenario 38: a fresh Incremental packet built at current HEAD ($realHeadForBudget) is approximately $realPacketChars section-content chars - at/over the 950000 budget.")
            }
        } catch {
            # Baseline == ToCommit means an empty incremental diff (nothing
            # changed) - Build-ReviewPacket may reasonably report "nothing
            # to review" rather than a packet; that is not a budget failure.
        }

        # 39: changed-line-to-context mapping - every changed range Get-
        # ChangedLineRanges reports for the Python scenario above is fully
        # contained within at least one merged context window.
        $rangesForMapping = Get-ChangedLineRanges -RepoRoot $tempRepo -DiffRangeArg @("HEAD") -RelPath "backend/sample.py"
        if ($rangesForMapping.Count -eq 0) {
            $failures.Add("Scenario 39: no changed-line ranges detected for backend/sample.py - cannot validate coverage mapping.")
        } else {
            $totalPyLines = (Get-Content -Encoding utf8 -LiteralPath (Join-Path $tempRepo "backend/sample.py")).Count
            $windowsForMapping = Merge-ContextWindows -Ranges $rangesForMapping -ContextLines $script:ExcerptContextLines -TotalLines $totalPyLines
            foreach ($r in $rangesForMapping) {
                $covered = @($windowsForMapping | Where-Object { $_.Start -le $r.Start -and $_.End -ge $r.End })
                if ($covered.Count -eq 0) {
                    $failures.Add("Scenario 39: changed range $($r.Start)-$($r.End) is not covered by any merged context window.")
                }
            }
        }

        # 40: unsupported-reference scan - a deliberately inserted
        # working-tree note is caught by Test-PacketHasUnsupportedReference.
        $deliberateBadNote = "Full content is available in the working tree at this path."
        $badHits = Test-PacketHasUnsupportedReference -Tooling_AuthoredText $deliberateBadNote
        if ($badHits.Count -eq 0) {
            $failures.Add("Scenario 40: Test-PacketHasUnsupportedReference did not flag a deliberately inserted working-tree note.")
        }
        $cleanHits = Test-PacketHasUnsupportedReference -Tooling_AuthoredText "Self-contained embedded context below - the combined unified diff above is authoritative."
        if ($cleanHits.Count -gt 0) {
            $failures.Add("Scenario 40: Test-PacketHasUnsupportedReference false-positived on clean, self-contained tooling text.")
        }
        # And the real packet build above (scenarios 33/34/35) must itself
        # carry zero authored-note hits, proving the end-to-end contract
        # (not just the standalone validator function).
        if ($pyPacket.AuthoredNotes -and (Test-PacketHasUnsupportedReference -Tooling_AuthoredText ($pyPacket.AuthoredNotes -join "`n")).Count -gt 0) {
            $failures.Add("Scenario 40: a real packet build's authored notes contain an unsupported working-tree reference.")
        }

        # ---------------------------------------------------------------
        # 41-50: MED-008 clean-source-tree review gate (Codex repair
        # finding: the evidence-freshness gate compared report git_commit
        # only to HEAD, but a dirty tree can include staged/unstaged
        # source on top of HEAD - Get-Med008DirtySourcePaths closes that
        # gap). Settle the disposable repo to a clean, committed state
        # first so each scenario below starts from a known baseline.
        # ---------------------------------------------------------------
        & git -C $tempRepo add -A *>$null
        & git -C $tempRepo commit -q -m "settle before clean-source-tree gate scenarios" --allow-empty *>$null

        # 41: clean source + untracked reports -> PASS (no violations).
        New-Item -ItemType Directory -Path (Join-Path $tempRepo "reports") -Force | Out-Null
        Set-Content -Path (Join-Path $tempRepo "reports/scenario41-evidence.md") -Value "evidence`n" -NoNewline
        $v41 = Get-Med008DirtySourcePaths -RepoRoot $tempRepo
        if ($v41.Count -ne 0) { $failures.Add("Scenario 41: clean source + untracked reports/ incorrectly reported $($v41.Count) violation(s).") }
        Remove-Item -Recurse -Force (Join-Path $tempRepo "reports") -ErrorAction SilentlyContinue

        # 42: unstaged backend-shaped change -> FAIL.
        New-Item -ItemType Directory -Path (Join-Path $tempRepo "backend") -Force | Out-Null
        Set-Content -Path (Join-Path $tempRepo "backend/scenario42.py") -Value "x = 1`n" -NoNewline
        & git -C $tempRepo add "backend/scenario42.py" *>$null
        & git -C $tempRepo commit -q -m "add backend/scenario42.py" *>$null
        Set-Content -Path (Join-Path $tempRepo "backend/scenario42.py") -Value "x = 2`n" -NoNewline
        $v42 = Get-Med008DirtySourcePaths -RepoRoot $tempRepo
        if (-not ($v42 | Where-Object { $_.Path -eq "backend/scenario42.py" -and $_.Unstaged })) {
            $failures.Add("Scenario 42: an unstaged backend change was not reported as a dirty-source violation.")
        }
        & git -C $tempRepo checkout -q -- "backend/scenario42.py" *>$null

        # 43: staged frontend-shaped change -> FAIL.
        New-Item -ItemType Directory -Path (Join-Path $tempRepo "frontend") -Force | Out-Null
        Set-Content -Path (Join-Path $tempRepo "frontend/scenario43.ts") -Value "export const x = 1;`n" -NoNewline
        & git -C $tempRepo add "frontend/scenario43.ts" *>$null
        & git -C $tempRepo commit -q -m "add frontend/scenario43.ts" *>$null
        Set-Content -Path (Join-Path $tempRepo "frontend/scenario43.ts") -Value "export const x = 2;`n" -NoNewline
        & git -C $tempRepo add "frontend/scenario43.ts" *>$null
        $v43 = Get-Med008DirtySourcePaths -RepoRoot $tempRepo
        if (-not ($v43 | Where-Object { $_.Path -eq "frontend/scenario43.ts" -and $_.Staged })) {
            $failures.Add("Scenario 43: a staged frontend change was not reported as a dirty-source violation.")
        }
        & git -C $tempRepo reset -q *>$null
        & git -C $tempRepo checkout -q -- "frontend/scenario43.ts" *>$null

        # 44: untracked source file -> FAIL.
        Set-Content -Path (Join-Path $tempRepo "backend/scenario44_untracked.py") -Value "y = 1`n" -NoNewline
        $v44 = Get-Med008DirtySourcePaths -RepoRoot $tempRepo
        if (-not ($v44 | Where-Object { $_.Path -eq "backend/scenario44_untracked.py" -and $_.Untracked })) {
            $failures.Add("Scenario 44: an untracked source file was not reported as a dirty-source violation.")
        }
        Remove-Item -Force (Join-Path $tempRepo "backend/scenario44_untracked.py") -ErrorAction SilentlyContinue

        # 45: modified documentation -> FAIL.
        Set-Content -Path (Join-Path $tempRepo "README.md") -Value "# base`nscenario45`n" -NoNewline
        $v45 = Get-Med008DirtySourcePaths -RepoRoot $tempRepo
        if (-not ($v45 | Where-Object { $_.Path -eq "README.md" })) {
            $failures.Add("Scenario 45: a modified documentation file (README.md) was not reported as a dirty-source violation.")
        }
        & git -C $tempRepo checkout -q -- "README.md" *>$null

        # 46: modified review tooling -> FAIL.
        New-Item -ItemType Directory -Path (Join-Path $tempRepo ".ai-workflow/scripts") -Force | Out-Null
        Set-Content -Path (Join-Path $tempRepo ".ai-workflow/scripts/scenario46.ps1") -Value "# v1`n" -NoNewline
        & git -C $tempRepo add ".ai-workflow/scripts/scenario46.ps1" *>$null
        & git -C $tempRepo commit -q -m "add .ai-workflow/scripts/scenario46.ps1" *>$null
        Set-Content -Path (Join-Path $tempRepo ".ai-workflow/scripts/scenario46.ps1") -Value "# v2`n" -NoNewline
        $v46 = Get-Med008DirtySourcePaths -RepoRoot $tempRepo
        if (-not ($v46 | Where-Object { $_.Path -eq ".ai-workflow/scripts/scenario46.ps1" })) {
            $failures.Add("Scenario 46: a modified review-tooling file was not reported as a dirty-source violation.")
        }
        & git -C $tempRepo checkout -q -- ".ai-workflow/scripts/scenario46.ps1" *>$null

        # 47: unstaged report -> PASS.
        New-Item -ItemType Directory -Path (Join-Path $tempRepo "reports") -Force | Out-Null
        Set-Content -Path (Join-Path $tempRepo "reports/scenario47.md") -Value "v1`n" -NoNewline
        & git -C $tempRepo add "reports/scenario47.md" *>$null
        & git -C $tempRepo commit -q -m "add reports/scenario47.md" *>$null
        Set-Content -Path (Join-Path $tempRepo "reports/scenario47.md") -Value "v2`n" -NoNewline
        $v47 = Get-Med008DirtySourcePaths -RepoRoot $tempRepo
        if ($v47 | Where-Object { $_.Path -eq "reports/scenario47.md" }) {
            $failures.Add("Scenario 47: an unstaged reports/ change was incorrectly reported as a dirty-source violation.")
        }
        & git -C $tempRepo checkout -q -- "reports/scenario47.md" *>$null

        # 48: untracked report -> PASS.
        Set-Content -Path (Join-Path $tempRepo "reports/scenario48_untracked.md") -Value "new`n" -NoNewline
        $v48 = Get-Med008DirtySourcePaths -RepoRoot $tempRepo
        if ($v48 | Where-Object { $_.Path -eq "reports/scenario48_untracked.md" }) {
            $failures.Add("Scenario 48: an untracked reports/ file was incorrectly reported as a dirty-source violation.")
        }
        Remove-Item -Force (Join-Path $tempRepo "reports/scenario48_untracked.md") -ErrorAction SilentlyContinue

        # 49: staged report -> FAIL (reports/ must never be staged/committed).
        Set-Content -Path (Join-Path $tempRepo "reports/scenario47.md") -Value "v3 staged`n" -NoNewline
        & git -C $tempRepo add "reports/scenario47.md" *>$null
        $v49 = Get-Med008DirtySourcePaths -RepoRoot $tempRepo
        if (-not ($v49 | Where-Object { $_.Path -eq "reports/scenario47.md" -and $_.Staged })) {
            $failures.Add("Scenario 49: a staged reports/ change was not reported as a dirty-source violation.")
        }
        & git -C $tempRepo reset -q *>$null
        & git -C $tempRepo checkout -q -- "reports/scenario47.md" *>$null
        Remove-Item -Recurse -Force (Join-Path $tempRepo "reports") -ErrorAction SilentlyContinue

        # 50: Get-Med008DirtySourcePaths is a pure git-state function,
        # never task-aware itself - task-scoping (MED-008 only, never
        # MED-009/generic reviews) happens exclusively at the call site
        # in this script's main body (gated on
        # $taskSpecificEvidenceGateEnabled, itself already covered by
        # Scenarios 25-28's Resolve-TaskContext/GateEnabled assertions
        # above) - confirmed here by checking the function's own
        # signature takes no TaskId/GateEnabled parameter at all.
        $dirtyPathsFunctionParams = (Get-Command Get-Med008DirtySourcePaths).Parameters.Keys
        if ($dirtyPathsFunctionParams -contains "TaskId" -or $dirtyPathsFunctionParams -contains "GateEnabled") {
            $failures.Add("Scenario 50: Get-Med008DirtySourcePaths unexpectedly takes a task-scoping parameter - it must stay a pure, task-agnostic git-state check, with scoping applied only at the call site.")
        }
        & git -C $tempRepo add -A *>$null
        & git -C $tempRepo commit -q -m "settle after clean-source-tree gate scenarios" --allow-empty *>$null

        # ---------------------------------------------------------------
        # 51-55: mandatory Playwright evidence field defense-in-depth
        # (Codex repair finding: overall_result alone was not trustworthy
        # - a focused/partial Playwright run could still report a clean
        # PASS). Get-Med008PlaywrightEvidenceFailures is a pure function
        # over an already-parsed field hashtable, so these scenarios
        # exercise it directly without needing real report files.
        # ---------------------------------------------------------------
        function New-AllPassPlaywrightFields {
            $f = @{
                overall_result = "PASS"; required_fields_not_run = "0"; required_fields_failed = "0"
                missing_required_fields = ""; failed_required_fields = ""
                run_id = "scenario-run-id"; json_freshness_result = "PASS"; json_parse_result = "PASS"
                playwright_exit_code = "0"; tests_interrupted = "0"
            }
            foreach ($req in $Med008RequiredPlaywrightFields) { $f[$req] = "PASS" }
            return $f
        }

        # 51: overall PASS but manager_flow=NOT_RUN -> gate FAIL.
        $f51 = New-AllPassPlaywrightFields
        $f51["manager_flow"] = "NOT_RUN"
        $failures51 = Get-Med008PlaywrightEvidenceFailures -ReportFields $f51 -RelReportPath "reports/.../playwright-validation.md"
        if ($failures51.Count -eq 0) { $failures.Add("Scenario 51: manager_flow=NOT_RUN with overall_result=PASS was not flagged by the defense-in-depth check.") }

        # 52: overall PASS but tenant_isolation field missing entirely -> FAIL.
        $f52 = New-AllPassPlaywrightFields
        $f52.Remove("tenant_isolation")
        $failures52 = Get-Med008PlaywrightEvidenceFailures -ReportFields $f52 -RelReportPath "reports/.../playwright-validation.md"
        if ($failures52.Count -eq 0) { $failures.Add("Scenario 52: a missing tenant_isolation field was not flagged by the defense-in-depth check.") }

        # 53: overall PASS but required_fields_not_run=1 (aggregate counter
        # disagrees with the individual fields, which all still say PASS -
        # the counter check must catch this independently) -> FAIL.
        $f53 = New-AllPassPlaywrightFields
        $f53["required_fields_not_run"] = "1"
        $failures53 = Get-Med008PlaywrightEvidenceFailures -ReportFields $f53 -RelReportPath "reports/.../playwright-validation.md"
        if ($failures53.Count -eq 0) { $failures.Add("Scenario 53: required_fields_not_run=1 was not flagged by the defense-in-depth check even though every individual field said PASS.") }

        # 54: every mandatory field genuinely PASS -> gate PASS (zero failures).
        $f54 = New-AllPassPlaywrightFields
        $failures54 = Get-Med008PlaywrightEvidenceFailures -ReportFields $f54 -RelReportPath "reports/.../playwright-validation.md"
        if ($failures54.Count -ne 0) { $failures.Add("Scenario 54: a genuinely complete, all-PASS Playwright evidence report was incorrectly flagged: $($failures54 -join '; ')") }

        # 55: a MED-009 (generic, non-MED-008) review must never require
        # the MED-008 Playwright field schema - Build-ReviewPacket with
        # the task-specific gate disabled must not even look at
        # playwright-validation.md's contents.
        & git -C $tempRepo checkout -q main *>$null
        $med009Packet55 = Build-ReviewPacket -RepoRoot $tempRepo -ProtectedBranches @("main") -TaskSpecificEvidenceGateEnabled $false
        if ($null -eq $med009Packet55) { $failures.Add("Scenario 55: a generic (non-MED-008) packet build unexpectedly failed/returned null.") }

        # ---------------------------------------------------------------
        # 56-61: stale/interrupted Playwright evidence defense-in-depth
        # (Codex repair finding: a crashed/killed Playwright invocation
        # could leave a stale prior-run JSON, or an interrupted test could
        # slip past required-field gating alone - overall_result must
        # never be trusted in isolation for either).
        # ---------------------------------------------------------------

        # 56: overall PASS but tests_interrupted=1 -> gate FAIL.
        $f56 = New-AllPassPlaywrightFields
        $f56["tests_interrupted"] = "1"
        $failures56 = Get-Med008PlaywrightEvidenceFailures -ReportFields $f56 -RelReportPath "reports/.../playwright-validation.md"
        if ($failures56.Count -eq 0) { $failures.Add("Scenario 56: tests_interrupted=1 with overall_result=PASS was not flagged by the defense-in-depth check.") }

        # 57: json_freshness_result=FAIL -> gate FAIL, even with every
        # other field otherwise PASS (a stale JSON must never be trusted).
        $f57 = New-AllPassPlaywrightFields
        $f57["json_freshness_result"] = "FAIL"
        $failures57 = Get-Med008PlaywrightEvidenceFailures -ReportFields $f57 -RelReportPath "reports/.../playwright-validation.md"
        if ($failures57.Count -eq 0) { $failures.Add("Scenario 57: json_freshness_result=FAIL was not flagged by the defense-in-depth check.") }

        # 58: json_parse_result=FAIL -> gate FAIL.
        $f58 = New-AllPassPlaywrightFields
        $f58["json_parse_result"] = "FAIL"
        $failures58 = Get-Med008PlaywrightEvidenceFailures -ReportFields $f58 -RelReportPath "reports/.../playwright-validation.md"
        if ($failures58.Count -eq 0) { $failures.Add("Scenario 58: json_parse_result=FAIL was not flagged by the defense-in-depth check.") }

        # 59: run_id missing/empty -> gate FAIL (cannot verify the
        # evidence came from a specific, identifiable invocation).
        $f59 = New-AllPassPlaywrightFields
        $f59["run_id"] = ""
        $failures59 = Get-Med008PlaywrightEvidenceFailures -ReportFields $f59 -RelReportPath "reports/.../playwright-validation.md"
        if ($failures59.Count -eq 0) { $failures.Add("Scenario 59: an empty run_id was not flagged by the defense-in-depth check.") }

        # 60: fresh, full-suite, all-PASS evidence (with every new
        # freshness/provenance field also PASS) -> gate PASS (zero
        # failures) - the new checks must never false-positive on a
        # genuinely clean run.
        $f60 = New-AllPassPlaywrightFields
        $failures60 = Get-Med008PlaywrightEvidenceFailures -ReportFields $f60 -RelReportPath "reports/.../playwright-validation.md"
        if ($failures60.Count -ne 0) { $failures.Add("Scenario 60: a genuinely fresh, complete, all-PASS Playwright evidence report was incorrectly flagged: $($failures60 -join '; ')") }

        # 61: a MED-009 (generic, non-MED-008) review path must remain
        # entirely unaffected by these new freshness/provenance checks -
        # same assertion as Scenario 55, confirming the task-specific gate
        # (not this function) is what scopes MED-008-only evidence
        # requirements, and this cycle's additions did not change that.
        $med009Packet61 = Build-ReviewPacket -RepoRoot $tempRepo -ProtectedBranches @("main") -TaskSpecificEvidenceGateEnabled $false
        if ($null -eq $med009Packet61) { $failures.Add("Scenario 61: a generic (non-MED-008) packet build unexpectedly failed/returned null after the freshness/provenance defense-in-depth additions.") }
    } finally {
        Remove-Item -Recurse -Force $tempRepo -ErrorAction SilentlyContinue
    }

    if ($failures.Count -gt 0) {
        Write-Host "Diff-collection validation FAILED:"
        foreach ($f in $failures) { Write-Host "  - $f" }
        exit 1
    }

    Write-Host "Diff-collection validation PASSED (61 scenarios, disposable repo at $tempRepo, now removed)."
    exit 0
}

# ===========================================================================
# -ValidateCompactEvidence: exercises Get-CompactEvidence against disposable
# temporary report files under the OS temp directory - never this repo's own
# reports/. Never invokes Codex.
# ===========================================================================
if ($ValidateCompactEvidence) {
    $failures = [System.Collections.Generic.List[string]]::new()
    $tempDir = Join-Path ([System.IO.Path]::GetTempPath()) ("review-compact-evidence-" + [System.Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $tempDir | Out-Null

    try {
        $passingReport = @(
            "# Quality gate run", "",
            "## Machine-readable summary", "",
            '```',
            "overall_result: PASS",
            "gate_count: 3",
            "failed_gate_count: 0",
            "backend_unit_test_count: 184",
            "backend_integration_test_count: 367",
            "backend_total_test_count: 551",
            "gate.backend-ruff: PASS",
            '```', "",
            "## backend-ruff - PASS (exit 0)", "",
            '```', ("x" * 5000), '```'
        ) -join "`n"

        # 1: a PASS report extracts every required field correctly.
        $evidence = Get-CompactEvidence -RawContent $passingReport -RelPath "test/passing.md" `
            -RequiredKeys @("overall_result", "backend_unit_test_count", "backend_integration_test_count", "backend_total_test_count") `
            -PassKeys @("overall_result")
        if ($evidence.Fields["overall_result"] -ne "PASS") { $failures.Add("Scenario 1: overall_result was not extracted as PASS.") }
        if ($evidence.Fields["backend_unit_test_count"] -ne "184") { $failures.Add("Scenario 1: backend_unit_test_count was not extracted as 184.") }
        if ($evidence.Fields["backend_integration_test_count"] -ne "367") { $failures.Add("Scenario 1: backend_integration_test_count was not extracted as 367.") }
        if ($evidence.Fields["backend_total_test_count"] -ne "551") { $failures.Add("Scenario 1: backend_total_test_count was not extracted as 551.") }

        # 2: the SHA-256 hash is included and matches a fresh computation.
        $expectedHash = Get-Sha256Hex -Content $passingReport
        if ($evidence.Hash -ne $expectedHash) { $failures.Add("Scenario 2: extracted hash does not match a fresh SHA-256 computation of the same content.") }

        # 3: the compact summary is far smaller than the raw report, and
        # never contains the raw report's verbose body text.
        if ($evidence.CompactChars -ge $evidence.RawChars) { $failures.Add("Scenario 3: compact summary is not smaller than the raw report.") }
        if ($evidence.CompactContent -match "x{100,}") { $failures.Add("Scenario 3 (raw log leakage): compact summary embeds the raw report's verbose body text.") }

        # 4: a failed gate (overall_result: FAIL) hard-fails extraction -
        # a compact summary must never be able to claim usable evidence
        # from a report that itself shows a failure.
        $failingReport = $passingReport -replace "overall_result: PASS", "overall_result: FAIL"
        $threwOnFail = $false
        try {
            Get-CompactEvidence -RawContent $failingReport -RelPath "test/failing.md" `
                -RequiredKeys @("overall_result") -PassKeys @("overall_result") | Out-Null
        } catch { $threwOnFail = $true }
        if (-not $threwOnFail) { $failures.Add("Scenario 4: Get-CompactEvidence did not hard-fail on overall_result: FAIL.") }

        # 5: a report missing the machine-readable summary block entirely
        # hard-fails extraction - never silently returns an empty/partial
        # summary that could be mistaken for a real (passing) one.
        $noMarkerReport = "# Quality gate run`n`nSome prose with no machine-readable summary block at all.`n"
        $threwOnMissing = $false
        try {
            Get-CompactEvidence -RawContent $noMarkerReport -RelPath "test/no-marker.md" `
                -RequiredKeys @("overall_result") -PassKeys @("overall_result") | Out-Null
        } catch { $threwOnMissing = $true }
        if (-not $threwOnMissing) { $failures.Add("Scenario 5: Get-CompactEvidence did not hard-fail on a report with no machine-readable summary block.") }

        # 6: a report whose summary block is missing a REQUIRED key
        # hard-fails, even if every present key says PASS.
        $missingKeyReport = @(
            "## Machine-readable summary", "",
            '```',
            "overall_result: PASS",
            '```'
        ) -join "`n"
        $threwOnMissingKey = $false
        try {
            Get-CompactEvidence -RawContent $missingKeyReport -RelPath "test/missing-key.md" `
                -RequiredKeys @("overall_result", "backend_unit_test_count") -PassKeys @("overall_result") | Out-Null
        } catch { $threwOnMissingKey = $true }
        if (-not $threwOnMissingKey) { $failures.Add("Scenario 6: Get-CompactEvidence did not hard-fail on a summary block missing a required key.") }

        # 7: migration-shaped report - target revision and every PASS-gated
        # constraint result extract correctly.
        $migrationReport = @(
            "# Migration validation", "",
            "## Machine-readable summary", "",
            '```',
            "target_revision: 00e7f6cca017",
            "upgrade_result: PASS",
            "downgrade_result: PASS",
            "reupgrade_result: PASS",
            "provider_exclusion_constraint: PASS",
            "room_exclusion_constraint: PASS",
            '```'
        ) -join "`n"
        $migEvidence = Get-CompactEvidence -RawContent $migrationReport -RelPath "test/migration.md" `
            -RequiredKeys @("target_revision", "upgrade_result", "downgrade_result", "reupgrade_result", "provider_exclusion_constraint", "room_exclusion_constraint") `
            -PassKeys @("upgrade_result", "downgrade_result", "reupgrade_result", "provider_exclusion_constraint", "room_exclusion_constraint")
        if ($migEvidence.Fields["target_revision"] -ne "00e7f6cca017") { $failures.Add("Scenario 7: target_revision was not extracted correctly.") }

        # 8: a migration report with one failed step (downgrade_result:
        # FAIL) hard-fails, even though every other field says PASS.
        $migrationFailReport = $migrationReport -replace "downgrade_result: PASS", "downgrade_result: FAIL"
        $threwOnMigFail = $false
        try {
            Get-CompactEvidence -RawContent $migrationFailReport -RelPath "test/migration-fail.md" `
                -RequiredKeys @("downgrade_result") -PassKeys @("upgrade_result", "downgrade_result", "reupgrade_result") | Out-Null
        } catch { $threwOnMigFail = $true }
        if (-not $threwOnMigFail) { $failures.Add("Scenario 8: Get-CompactEvidence did not hard-fail on a migration report with a failed step.") }
    } finally {
        Remove-Item -Recurse -Force $tempDir -ErrorAction SilentlyContinue
    }

    if ($failures.Count -gt 0) {
        Write-Host "Compact-evidence validation FAILED:"
        foreach ($f in $failures) { Write-Host "  - $f" }
        exit 1
    }

    Write-Host "Compact-evidence validation PASSED (8 scenarios)."
    exit 0
}

if (-not (Test-CommandAvailable "codex")) {
    Write-Error "codex CLI not found on PATH. Install with: npm install -g @openai/codex"
    exit 1
}

Set-Location $root

$config = Get-WorkflowConfig

$taskContext = Resolve-TaskContext -RepoRoot $root -ExplicitTaskId $TaskId
$resolvedTaskId = $taskContext.ResolvedTaskId
$taskDetectionSource = $taskContext.DetectionSource
$taskSpecificEvidenceGateEnabled = $taskContext.GateEnabled
$requiredTaskSpecificReportCount = if ($taskSpecificEvidenceGateEnabled) { 5 } else { 0 }

Write-Host "resolved_task_id: $(if ($resolvedTaskId) { $resolvedTaskId } else { '(none)' })"
Write-Host "task_detection_source: $taskDetectionSource"
Write-Host "task_specific_evidence_gate: $(if ($taskSpecificEvidenceGateEnabled) { 'enabled' } else { 'disabled' })"
Write-Host "task_specific_evidence_required_report_count: $requiredTaskSpecificReportCount"

# MED-008 repair cycle (Codex finding): an OFFICIAL MED-008 review
# requires a clean source tree (reports/ excepted) BEFORE the packet is
# built or Codex is invoked - see Get-Med008DirtySourcePaths above.
# Scoped to the task-specific gate (never a generic contract change for
# every other task's review) per this cycle's own explicit preference,
# AND only for a genuine official review - never -DryRun/
# -ValidateProvenance, which are tooling/inspection aids that
# deliberately build a packet without invoking Codex or producing any
# evidence-bearing review result, and would otherwise be unusable while
# iterating on this very script's own uncommitted changes.
if ($taskSpecificEvidenceGateEnabled -and -not $DryRun -and -not $ValidateProvenance) {
    $dirtySourcePaths = Get-Med008DirtySourcePaths -RepoRoot $root
    if ($dirtySourcePaths.Count -gt 0) {
        Write-Host "review_source_tree_clean: false"
        foreach ($violation in $dirtySourcePaths) {
            Write-Host "dirty_source_path: $($violation.Path)"
            Write-Host "dirty_source_status: $($violation.Status)"
        }
        Write-Error ("Official MED-008 review refused: the source tree is not clean (reports/ is the only allowed dirty path, and even a REPORTS/ path must never be staged). " +
            "Commit every source/config/doc/test change first, regenerate evidence for the new HEAD, then re-run this review. " +
            "$($dirtySourcePaths.Count) dirty path(s) listed above.")
        exit 1
    }
    Write-Host "review_source_tree_clean: true"
}

$packet = Build-ReviewPacket -RepoRoot $root -ProtectedBranches $config.protectedBranches `
    -Incremental:$Incremental -BaselineCommit $BaselineCommit -ToCommit $ToCommit `
    -ExcludeContextManifest:$ExcludeContextManifest -IncludeVerboseEvidence:$IncludeVerboseEvidence `
    -TaskSpecificEvidenceGateEnabled $taskSpecificEvidenceGateEnabled

if ($packet.Mode -eq "nothing-to-review") {
    Write-Host $packet.NothingToReviewReason
    exit 0
}
if ($packet.Mode -eq "clean-committed-range") {
    Write-Host "Working tree is clean - reviewing the committed range $($packet.DiffRangeArg[0]) instead."
}
if ($packet.Mode -eq "incremental") {
    Write-Host "Incremental review: baseline $($packet.DiffRangeArg[0]) -> current HEAD."
}

$branch = (& git rev-parse --abbrev-ref HEAD).Trim()
$taskId = ($branch -replace '[\\/:*?"<>|]', '-')
$taskReportsDir = Join-Path $root "reports\$taskId"

$promptPath       = Join-Path $taskReportsDir "codex-review-prompt.md"
$packetPath       = Join-Path $taskReportsDir "codex-review-packet.md"
$rawOutputPath    = Join-Path $taskReportsDir "codex-review-raw.txt"
$jsonOutputPath   = Join-Path $taskReportsDir "codex-review.json"
$stderrPath       = Join-Path $taskReportsDir "codex-review-stderr.txt"
$schemaPath       = Join-Path $root ".ai-workflow\prompts\review-output-schema.json"

# ---------------------------------------------------------------------------
# Size handling: drop lowest-priority (highest Tier number) sections first,
# largest-first within a tier, until under budget. Never truncate a
# section's content - only drop it whole, and record it as omitted.
# Lowered from 1,300,000 (MED-004 repair, this round): that value was
# raised for legitimate reasons (see history below), but turned out to sit
# ABOVE a hard, external ceiling this script did not previously know
# about - Codex's own `turn/start` call rejects any input over 1,048,576
# characters outright (`Input exceeds the maximum length of 1048576
# characters`, observed directly in codex-review-stderr.txt), and that
# input is the packet PLUS the ~3,800-char prompt template PLUS several
# more thousand characters of overhead Codex's own CLI adds on top (schema
# serialization, sandbox/system instructions - not something this script
# controls or can measure in advance). 950,000 leaves comfortable headroom
# below that hard ceiling even accounting for that unmeasured overhead.
# This is a real ceiling, not a preference - it cannot be raised away; the
# only lever left is dropping/hint-pinning individual files (see
# $authTestCoverageHints below) exactly as already done for
# test_auth_api.py's split.
#
# History: originally 900,000. Raised to 1,300,000 in an earlier MED-004
# repair round when splitting test_auth_api.py alone wasn't enough to stop
# a long-running branch's ever-growing merge-base diff from dropping a
# DIFFERENT file each round - that reasoning is still correct in spirit,
# it just picked a number above a limit nobody had hit yet.
# ---------------------------------------------------------------------------
$MaxPacketChars = 950000
$sections = $packet.Sections

# Incremental mode's Tier 2 (fixed auth context, baseline evidence,
# frontend-unchanged evidence) must NOT be droppable the way FullBranch's
# Tier 2 (the full diff - now itself promoted to Tier 1, see
# Build-ReviewPacket) historically was - only Tier 3 is fair game in
# Incremental mode. FullBranch mode's threshold is unchanged.
$dropThreshold = if ($packet.Mode -eq "incremental") { 2 } else { 1 }

function Get-TotalChars {
    param([System.Collections.Generic.List[hashtable]]$Secs)
    $total = 0
    foreach ($s in $Secs) { $total += $s.Content.Length }
    return $total
}

$totalChars = Get-TotalChars -Secs $sections
if ($totalChars -gt $MaxPacketChars) {
    $droppable = $sections | Where-Object { $_.Tier -gt $dropThreshold } | Sort-Object -Property Tier -Descending
    foreach ($candidate in $droppable) {
        if ($totalChars -le $MaxPacketChars) { break }
        $sections.Remove($candidate) | Out-Null
        $packet.Omitted.Add(@{ Path = $candidate.Path; Reason = "dropped: packet exceeded the $MaxPacketChars-character size budget" })
        $totalChars = Get-TotalChars -Secs $sections
    }
}

# --- Re-run the same already-embedded dedup after the size-drop loop
# above: dropping a section removes it from $sections, so a genuinely
# budget-dropped file is (correctly) not in $sections any more and stays
# listed as omitted - this call only catches the case where a section
# survives the drop but an earlier Add-Omitted call for that same
# (now-stale) reason was never cleaned up.
Remove-AlreadyEmbeddedOmissions -Sections $sections -Omitted $packet.Omitted

$finalTotalChars = Get-TotalChars -Secs $sections
if ($finalTotalChars -gt $MaxPacketChars -or $packet.MissingGoverningDocsCount -eq $packet.GoverningDocsCount) {
    $failLines = @(
        "# Codex review - FAILED (could not build a meaningful review packet)",
        "",
        "Reason: " + $(if ($finalTotalChars -gt $MaxPacketChars) {
            "even after dropping every droppable section, the packet is $finalTotalChars characters, over the $MaxPacketChars budget."
        } else {
            "none of the governing documents ($($governingDocs -join ', ')) could be found."
        }),
        "",
        "No Codex invocation was attempted. This is a tooling failure, not a review outcome."
    )
    Write-WorkflowReport -Name "review-latest.md" -Content ($failLines -join "`n")
    Write-Error "Cannot build a meaningful review packet - see reports/review-latest.md."
    exit 1
}

# ---------------------------------------------------------------------------
# Assemble and save the packet + prompt, then invoke Codex
# ---------------------------------------------------------------------------
$packetLines = @("# Review packet", "", "Generated for task branch `"$branch`".", "")
foreach ($s in ($sections | Sort-Object -Property Tier, Path)) {
    $packetLines += "## $($s.Title)"
    $packetLines += ""
    $packetLines += $s.Content
    $packetLines += ""
}
if ($packet.EmbeddedEvidence.Count -gt 0) {
    $packetLines += "## Embedded evidence files"
    $packetLines += ""
    $packetLines += "Excluded from the generic reports/ collection pass above, but explicitly"
    $packetLines += "allowlisted and embedded in full elsewhere in this packet as review"
    $packetLines += "evidence. These must NOT also appear under `"Omitted files`" below."
    $packetLines += ""
    foreach ($e in ($packet.EmbeddedEvidence | Sort-Object -Property Path)) {
        $packetLines += "- $($e.Path) - $($e.Description)"
    }
    $packetLines += ""
}
if ($packet.Omitted.Count -gt 0) {
    $packetLines += "## Omitted files"
    $packetLines += ""
    foreach ($o in ($packet.Omitted | Sort-Object -Property Path)) {
        $packetLines += "- $($o.Path) ($($o.Reason))"
    }
    $packetLines += ""
}
$packetContent = $packetLines -join "`n"
Write-Utf8File -Path $packetPath -Content $packetContent

$promptTemplate = Get-Content -Raw -Encoding utf8 -Path (Join-Path $root ".ai-workflow\prompts\review.md")
Write-Utf8File -Path $promptPath -Content $promptTemplate

if ($ValidateProvenance) {
    $failures = [System.Collections.Generic.List[string]]::new()
    $embeddedPathSet = @($packet.EmbeddedEvidence | ForEach-Object { $_.Path })
    $omittedPathSet = @($packet.Omitted | ForEach-Object { $_.Path })
    $selfReferential = @(
        "reports/review-latest.md",
        "$taskId/codex-review-packet.md", "$taskId/codex-review-prompt.md",
        "$taskId/codex-review-raw.txt", "$taskId/codex-review-stderr.txt",
        "$taskId/codex-review.json"
    )

    # 1 & 5: generic report noise and this tooling's own output stay excluded.
    foreach ($p in $selfReferential) {
        $embeddedMatch = @($embeddedPathSet | Where-Object { $_ -like "*$p" -or $_ -eq $p })
        if ($embeddedMatch.Count -gt 0) {
            $failures.Add("Self-referential/generic path '$p' was embedded as evidence - it must never be.")
        }
    }

    # 2 & 3: migration evidence embedded when present, and never also omitted.
    if (Test-Path (Join-Path $root "reports\migration-validation-latest.md")) {
        if ($embeddedPathSet -notcontains "reports/migration-validation-latest.md") {
            $failures.Add("reports/migration-validation-latest.md exists but was not embedded as evidence.")
        }
        if ($omittedPathSet -contains "reports/migration-validation-latest.md") {
            $failures.Add("reports/migration-validation-latest.md is both embedded as evidence and listed as omitted.")
        }
    }

    # 4: quality-gate evidence follows the same rule.
    if (Test-Path (Join-Path $root "reports\quality-gates-latest.md")) {
        if ($embeddedPathSet -notcontains "reports/quality-gates-latest.md") {
            $failures.Add("reports/quality-gates-latest.md exists but was not embedded as evidence.")
        }
        if ($omittedPathSet -contains "reports/quality-gates-latest.md") {
            $failures.Add("reports/quality-gates-latest.md is both embedded as evidence and listed as omitted.")
        }
    }

    # 6: no path appears in both embedded-evidence and omitted, for any path.
    $overlap = @($embeddedPathSet | Where-Object { $omittedPathSet -contains $_ })
    if ($overlap.Count -gt 0) {
        $failures.Add("Path(s) appear in both embedded-evidence and omitted: $($overlap -join ', ')")
    }

    # 8: every governing document that exists on disk is embedded exactly
    # once in $sections (as its own "Governing document: ..." section) and
    # never also appears under "## Omitted files" - this is the exact
    # contradiction the LOW finding reported for tasks/current/task.md.
    $normalizedOmitted = [System.Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    foreach ($p in $omittedPathSet) { [void]$normalizedOmitted.Add((ConvertTo-NormalizedReviewPath $p)) }
    foreach ($doc in $governingDocs) {
        $full = Join-Path $root $doc
        if (-not (Test-Path $full)) { continue }
        $displayPath = $doc -replace '\\', '/'
        $matchingSections = @($packet.Sections | Where-Object {
            (ConvertTo-NormalizedReviewPath $_.Path) -eq (ConvertTo-NormalizedReviewPath $displayPath)
        })
        if ($matchingSections.Count -ne 1) {
            $failures.Add("Governing document '$displayPath' is embedded $($matchingSections.Count) time(s); expected exactly 1.")
        }
        if ($normalizedOmitted.Contains((ConvertTo-NormalizedReviewPath $displayPath))) {
            $failures.Add("Governing document '$displayPath' is embedded but also appears under '## Omitted files'.")
        }
    }

    # 9: normalized-path dedup itself - a backslash path and its
    # forward-slash equivalent, and a casing variant, must compare equal.
    if ((ConvertTo-NormalizedReviewPath "tasks\current\task.md") -ne (ConvertTo-NormalizedReviewPath "tasks/current/task.md")) {
        $failures.Add("Path normalization does not dedup backslash vs forward-slash paths.")
    }
    if ((ConvertTo-NormalizedReviewPath "Tasks/Current/Task.md") -ne (ConvertTo-NormalizedReviewPath "tasks/current/task.md")) {
        $failures.Add("Path normalization does not dedup casing variants.")
    }
    if ((ConvertTo-NormalizedReviewPath "./tasks/current/task.md") -ne (ConvertTo-NormalizedReviewPath "tasks/current/task.md")) {
        $failures.Add("Path normalization does not strip a redundant leading './'.")
    }

    # 7: deterministic ordering - re-running Sort-Object on the same input
    # twice must produce identical output (the packet renders both lists via
    # `Sort-Object -Property Path`, so this is what "reproducible packet
    # ordering" actually reduces to).
    $sortedOnce = ($omittedPathSet | Sort-Object) -join "|"
    $sortedTwice = ($omittedPathSet | Sort-Object | Sort-Object) -join "|"
    if ($sortedOnce -ne $sortedTwice) {
        $failures.Add("Omitted-file ordering is not deterministic across repeated sorts.")
    }

    if ($failures.Count -gt 0) {
        Write-Host "Provenance validation FAILED:"
        foreach ($f in $failures) { Write-Host "  - $f" }
        exit 1
    }

    Write-Host "Provenance validation PASSED:"
    Write-Host "  - embedded evidence: $($embeddedPathSet -join ', ')"
    Write-Host "  - omitted: $($omittedPathSet.Count) path(s), none overlapping embedded evidence"
    Write-Host "  - self-referential/generic report paths correctly excluded from embedded evidence"
    exit 0
}

if ($DryRun) {
    Write-Host "Dry run: packet written to $packetPath ($finalTotalChars chars), prompt written to $promptPath."
    Write-Host "Mode: $($packet.Mode). Reviewed-file candidates: $($packet.ReviewedCandidates.Count); omitted: $($packet.Omitted.Count)."
    Write-Host "Budget: $MaxPacketChars chars (drop threshold: Tier > $dropThreshold)."
    $tierGroups = $sections | Group-Object -Property Tier | Sort-Object -Property Name
    foreach ($g in $tierGroups) {
        $tierChars = ($g.Group | ForEach-Object { $_.Content.Length } | Measure-Object -Sum).Sum
        Write-Host "  Tier $($g.Name): $($g.Count) section(s), $tierChars chars."
    }
    $largest = $sections | Sort-Object -Property { $_.Content.Length } -Descending | Select-Object -First 5
    Write-Host "Largest 5 sections:"
    foreach ($s in $largest) {
        Write-Host "  $($s.Content.Length) chars - Tier $($s.Tier) - $($s.Title)"
    }
    Write-Host "Codex was NOT invoked (-DryRun)."
    exit 0
}

# ---------------------------------------------------------------------------
# MED-008 evidence-completeness gate (Codex repair finding: smoke/
# Playwright/backup-restore/runtime evidence was run live but never
# persisted, so a real review could proceed with no proof those gates
# actually passed). A REAL Codex invocation refuses to start at all - not
# merely a Tier-1 "NOT AVAILABLE" placeholder section - unless every one
# of these five reports exists, has overall_result: PASS, and embeds the
# exact commit under review.
#
# Scoped to $taskSpecificEvidenceGateEnabled (see Resolve-TaskContext above):
# only runs when the resolved task ID is exactly MED-008. Any other resolved
# task - including one with stale/missing MED-008 reports still sitting in
# reports/ from a prior cycle - is never blocked or required to produce
# this evidence.
# ---------------------------------------------------------------------------
$med008MissingOrStale = if ($taskSpecificEvidenceGateEnabled) {
    Get-Med008EvidenceGateFailures -RepoRoot $root -EffectiveTargetCommit $packet.EffectiveTargetCommit
} else {
    @()
}
if ($med008MissingOrStale.Count -gt 0) {
    Write-Host "Refusing to invoke Codex: MED-008 acceptance evidence is incomplete or stale:" -ForegroundColor Red
    foreach ($reason in $med008MissingOrStale) { Write-Host "  - $reason" -ForegroundColor Red }
    Write-Host "Generate fresh evidence against the current HEAD ($($packet.EffectiveTargetCommit)) before running the official review." -ForegroundColor Red
    exit 1
}

$stdinPath = Join-Path $taskReportsDir "codex-review-stdin.tmp.md"
Write-Utf8File -Path $stdinPath -Content ($promptTemplate + "`n`n" + $packetContent)

$codexArgs = @(
    "exec", "--sandbox", "read-only", "--skip-git-repo-check", "-C", $root,
    "--output-schema", $schemaPath,
    "--output-last-message", $rawOutputPath,
    "-"
)
$result = Invoke-CapturedCommand -FilePath "codex" -ArgumentList $codexArgs -StandardInputPath $stdinPath
Remove-Item $stdinPath -ErrorAction SilentlyContinue

Write-Utf8File -Path $stderrPath -Content ($result.Stderr ?? "")

# ---------------------------------------------------------------------------
# Validate the outcome - exit code 0 alone is never sufficient.
# ---------------------------------------------------------------------------
$failureReasons = [System.Collections.Generic.List[string]]::new()
$rawOutput = $null
$parsed = $null

if ($result.ExitCode -ne 0) {
    $failureReasons.Add("Codex process exited $($result.ExitCode).")
} elseif (-not (Test-Path $rawOutputPath)) {
    $failureReasons.Add("Codex exited 0 but did not write an output-last-message file.")
} else {
    $rawOutput = Get-Content -Raw -Encoding utf8 -Path $rawOutputPath
    if ([string]::IsNullOrWhiteSpace($rawOutput)) {
        $failureReasons.Add("Codex's last-message output file is empty.")
    } else {
        try {
            $parsed = $rawOutput | ConvertFrom-Json -ErrorAction Stop
        } catch {
            $failureReasons.Add("Codex output did not parse as valid JSON: $($_.Exception.Message)")
        }
    }
}

$suspiciousPhrases = @(
    "could not perform the review", "command execution is blocked",
    "createprocesswithlogonw", "windows sandbox", "no working shell session",
    "cannot access the repository", "could not inspect the",
    "i need one of these", "could not run"
)
if ($rawOutput) {
    foreach ($phrase in $suspiciousPhrases) {
        if ($rawOutput.ToLowerInvariant().Contains($phrase)) {
            $failureReasons.Add("Output contains a phrase indicating Codex could not inspect the repository ('$phrase').")
        }
    }
}

if ($parsed) {
    $allowedStatuses = @("APPROVED", "CHANGES_REQUIRED", "REJECTED", "REVIEW_INCOMPLETE")
    if (-not $allowedStatuses.Contains([string]$parsed.status)) {
        $failureReasons.Add("status '$($parsed.status)' is not one of $($allowedStatuses -join ', ').")
    }
    $reviewedFiles = @($parsed.reviewed_files)
    if ($reviewedFiles.Count -eq 0) {
        $failureReasons.Add("reviewed_files is empty.")
    }
    if ([string]$parsed.status -eq "REVIEW_INCOMPLETE") {
        $failureReasons.Add("Codex reported REVIEW_INCOMPLETE: $($parsed.summary)")
    }
}

$fence3 = [string]::new('`', 3)

if ($failureReasons.Count -gt 0) {
    $lines = @(
        "# Codex review - FAILED (no valid completed review)",
        "",
        "Command: $($result.Command)",
        "Prompt file: $promptPath",
        "Packet file: $packetPath",
        "Raw output file: $rawOutputPath",
        "Stderr file: $stderrPath",
        "Exit code: $($result.ExitCode)",
        "",
        "## Failure reasons",
        ""
    )
    foreach ($r in $failureReasons) { $lines += "- $r" }
    $lines += @(
        "",
        "## Raw output (if any)",
        $fence3,
        ($rawOutput ?? "(none)"),
        $fence3,
        "",
        "## Result",
        "No valid completed review was produced. Do not treat this as 'no findings' -",
        "it is a process/validation failure. See the failure reasons above."
    )
    Write-WorkflowReport -Name "review-latest.md" -Content ($lines -join "`n")
    if ($rawOutput) { Write-Utf8File -Path $jsonOutputPath -Content $rawOutput }
    Write-Error "Codex review did not produce a valid completed review. See reports/review-latest.md."
    exit 1
}

# Valid completed review from here on.
$prettyJson = $parsed | ConvertTo-Json -Depth 10
Write-Utf8File -Path $jsonOutputPath -Content $prettyJson

$lines = @(
    "# Codex review - completed",
    "",
    "Command: $($result.Command)",
    "Prompt file: $promptPath",
    "Packet file: $packetPath",
    "Raw output file: $rawOutputPath",
    "JSON output file: $jsonOutputPath",
    "Stderr file: $stderrPath",
    "Exit code: $($result.ExitCode)",
    "",
    "## Status: $($parsed.status)",
    "",
    "## Summary",
    $parsed.summary,
    "",
    "## Reviewed files ($(@($parsed.reviewed_files).Count))",
    ""
)
foreach ($f in @($parsed.reviewed_files)) { $lines += "- $f" }
$lines += @("", "## Omitted files (per Codex, $(@($parsed.omitted_files).Count))", "")
foreach ($f in @($parsed.omitted_files)) { $lines += "- $f" }
$lines += @("", "## Findings ($(@($parsed.findings).Count))", "")
if (@($parsed.findings).Count -eq 0) {
    $lines += "(none)"
} else {
    foreach ($finding in @($parsed.findings)) {
        $lines += "### [$($finding.severity)] $($finding.file) $(if ($finding.line) { ":$($finding.line)" })"
        $lines += "- Problem: $($finding.problem)"
        $lines += "- Impact: $($finding.impact)"
        $lines += "- Required fix: $($finding.required_fix)"
        if ($finding.required_test) { $lines += "- Required test: $($finding.required_test)" }
        $lines += ""
    }
}
$lines += @(
    "## Result",
    "Valid completed review (status: $($parsed.status)). This is a real review",
    "outcome, not merely a process exit code - stopping for human approval."
)
Write-WorkflowReport -Name "review-latest.md" -Content ($lines -join "`n")

Write-Host "Codex review completed (status: $($parsed.status)). See reports/review-latest.md - stopping for human approval."
