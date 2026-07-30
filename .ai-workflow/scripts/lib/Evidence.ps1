# MED-008 repair cycle (Codex finding): shared helpers for writing
# persisted, compact, deterministic acceptance-evidence reports under
# reports/feature-med-008-internal-test-environment-e2e-stabilization/ -
# never committed (reports/ is git-ignored from commits by policy; see
# CLAUDE.md), never containing a credential/cookie/token/raw-PII value.
#
# Every report follows the same "## Machine-readable summary" fenced
# key:value block convention run-review.ps1's own Get-CompactEvidence
# already parses for reports/quality-gates-latest.md and reports/
# migration-validation-latest.md (see that script) - these MED-008
# evidence reports are extracted the exact same way.

function Get-CurrentGitCommit {
    param([string]$RepoRoot)
    return ((& git -C $RepoRoot rev-parse HEAD) | Out-String).Trim()
}

function Get-UtcTimestamp {
    return [DateTime]::UtcNow.ToString("yyyy-MM-ddTHH:mm:ssZ")
}

function Write-EvidenceReportAtomic {
    # Writes $Content to $Path atomically: a temp file in the SAME
    # directory (so the final Move-Item is a same-volume rename, not a
    # copy) is written and validated complete before replacing whatever
    # was at $Path - a reader can never observe a half-written report,
    # and a failed write never leaves a misleading stale PASS report
    # silently in place (the temp file is removed on failure instead).
    param(
        [Parameter(Mandatory)][string]$Path,
        [Parameter(Mandatory)][string]$Content
    )
    $directory = Split-Path -Parent $Path
    if (-not (Test-Path -LiteralPath $directory)) {
        New-Item -ItemType Directory -Path $directory -Force | Out-Null
    }
    $tempPath = "$Path.tmp-$([System.Guid]::NewGuid().ToString('N'))"
    try {
        Set-Content -LiteralPath $tempPath -Value $Content -Encoding utf8 -NoNewline
        Move-Item -LiteralPath $tempPath -Destination $Path -Force
    } catch {
        if (Test-Path -LiteralPath $tempPath) { Remove-Item -LiteralPath $tempPath -Force }
        throw
    }
}

function New-MachineReadableSummaryBlock {
    # $Fields: ordered hashtable/dictionary of key -> value (values are
    # coerced to string; booleans become "true"/"false" to match the
    # rest of this repository's report convention).
    param([Parameter(Mandatory)][System.Collections.Specialized.OrderedDictionary]$Fields)
    $lines = [System.Collections.Generic.List[string]]::new()
    $lines.Add("## Machine-readable summary")
    $lines.Add("")
    $lines.Add('```')
    foreach ($key in $Fields.Keys) {
        $value = $Fields[$key]
        if ($value -is [bool]) { $value = $value.ToString().ToLowerInvariant() }
        $lines.Add("${key}: $value")
    }
    $lines.Add('```')
    return ($lines -join "`n")
}
