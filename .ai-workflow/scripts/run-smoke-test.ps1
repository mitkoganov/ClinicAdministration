# MED-008: single-command smoke test for the internal test environment.
# Run AFTER the test compose stack is up and seeded (see
# docs/internal-testing.md). Never touches the normal developer database
# - it only ever talks to the running HTTP endpoints of the internal test
# stack, using a seeded synthetic test account.
#
# Usage (SEED_OWNER_PASSWORD is REQUIRED - the seeded owner account's
# password, set the same way it was supplied to `python -m app.seed`;
# there is no committed fallback value). Read from your own shell export
# OR from `.env.test-environment` (MED-008 repair cycle, Codex tooling
# finding - see `Import-TestEnvFile` in lib/EnvFile.ps1: an already-
# exported shell value always wins over the file):
#   $env:SEED_OWNER_PASSWORD = "<the-password-you-seeded-with>"
#   pwsh -NoProfile -File .ai-workflow/scripts/run-smoke-test.ps1
#   pwsh -NoProfile -File .ai-workflow/scripts/run-smoke-test.ps1 -BackendUrl http://localhost:8000 -FrontendUrl http://localhost:3000
#   pwsh -NoProfile -File .ai-workflow/scripts/run-smoke-test.ps1 -EnvFile .env.test-environment
#   pwsh -NoProfile -File .ai-workflow/scripts/run-smoke-test.ps1 -ReportPath "reports/feature-med-008-internal-test-environment-e2e-stabilization/smoke-validation.md"
#
# -ReportPath (MED-008 repair cycle, Codex finding: this test was run
# live but its result was never persisted, so a review could not verify
# it had actually happened) - writes a compact, deterministic,
# credential-free evidence report (see lib/Evidence.ps1) atomically, on
# EVERY exit path, not only a full PASS run. A second Codex finding (same
# repair cycle) caught the first version of this: an early preflight
# failure (e.g. missing SEED_OWNER_PASSWORD) used to `exit` directly,
# bypassing the report writer entirely - the ENTIRE script body below now
# runs inside one try/finally, so the finalizer in `Write-
# SmokeEvidenceIfRequested` always runs, whichever step (preflight or
# runtime) actually failed. Optional - omit -ReportPath to run exactly as
# before, with no report written.
#
# Exit code is non-zero on the first failing step. Never dumps cookies,
# passwords, env-file contents, or response bodies that could contain
# PII - only concise PASS/FAIL lines and HTTP status codes.

param(
    # 127.0.0.1, never "localhost" - some Windows/PowerShell HttpClient
    # configurations resolve "localhost" to ::1 first and stall against
    # an IPv4-only published Docker port, even though curl/the browser
    # resolve it fine. This is unrelated to (and does not need) the
    # localhost-only canonical hostname Playwright's browser session
    # requires (see frontend/playwright.config.ts) - a plain
    # Invoke-RestMethod call has no SameSite-cookie cross-site concept.
    [string]$BackendUrl = "http://127.0.0.1:8000",
    [string]$FrontendUrl = "http://127.0.0.1:3000",
    [string]$OwnerEmail = "owner@internal-test.example.test",
    [int]$TimeoutSeconds = 10,
    [string]$EnvFile = ".env.test-environment",
    [string]$ReportPath = ""
)

$ErrorActionPreference = "Stop"
$stepNumber = 0
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
. (Join-Path $PSScriptRoot "lib\Evidence.ps1")
. (Join-Path $PSScriptRoot "lib\EnvFile.ps1")
$stepResults = [ordered]@{}
# Single evidence-finalization path (Codex repair finding, MED-008 repair
# cycle) - every one of these is set from exactly one place (the outer
# catch, or a specific preflight throw below), never left stale from a
# previous run, and `finally` below is the ONLY place that ever writes a
# report - no early `exit` anywhere in this script bypasses it.
$phase = "preflight"
$failedStep = "none"
$safeErrorCode = "none"
$overallResult = "FAIL"
$readyBody = $null
$session = $null
$csrfToken = $null
$OwnerPassword = $null

function Test-Step {
    param(
        [string]$Name,
        [scriptblock]$Action
    )
    $script:stepNumber += 1
    try {
        & $Action
        Write-Host ("[{0}] PASS - {1}" -f $script:stepNumber, $Name) -ForegroundColor Green
        $script:stepResults[$Name] = "PASS"
    } catch {
        Write-Host ("[{0}] FAIL - {1}: {2}" -f $script:stepNumber, $Name, $_.Exception.Message) -ForegroundColor Red
        $script:stepResults[$Name] = "FAIL"
        $script:failedStep = $Name
        $script:safeErrorCode = "runtime_step_failed"
        throw "Smoke test failed at step $($script:stepNumber): $Name"
    }
}

function Write-SmokeEvidenceIfRequested {
    if (-not $ReportPath) { return }
    $stepsPassed = ($stepResults.Values | Where-Object { $_ -eq "PASS" }).Count
    $stepsFailed = ($stepResults.Values | Where-Object { $_ -eq "FAIL" }).Count
    $fields = [ordered]@{
        evidence_type         = "smoke"
        git_commit            = Get-CurrentGitCommit -RepoRoot $repoRoot
        environment           = "test"
        frontend_url          = $FrontendUrl
        backend_url           = $BackendUrl
        phase                 = $script:phase
        failed_step           = $script:failedStep
        safe_error_code       = $script:safeErrorCode
        steps_total           = $stepNumber
        steps_passed          = $stepsPassed
        steps_failed          = $stepsFailed
        migration_up_to_date  = [bool]($readyBody -and $readyBody.migration_up_to_date)
        login_result          = if ($stepResults.Contains("login succeeds")) { $stepResults["login succeeds"] } else { "NOT_RUN" }
        tenant_context_result = if ($stepResults.Contains("tenant context resolves")) { $stepResults["tenant context resolves"] } else { "NOT_RUN" }
        patients_result       = if ($stepResults.Contains("patients endpoint succeeds")) { $stepResults["patients endpoint succeeds"] } else { "NOT_RUN" }
        appointments_result   = if ($stepResults.Contains("appointments endpoint succeeds")) { $stepResults["appointments endpoint succeeds"] } else { "NOT_RUN" }
        notification_result   = if ($stepResults.Contains("notification settings endpoint succeeds")) { $stepResults["notification settings endpoint succeeds"] } else { "NOT_RUN" }
        logout_result         = if ($stepResults.Contains("logout succeeds")) { $stepResults["logout succeeds"] } else { "NOT_RUN" }
        overall_result        = $script:overallResult
        completed_at_utc      = Get-UtcTimestamp
    }
    $body = [System.Collections.Generic.List[string]]::new()
    $body.Add("# MED-008 smoke test evidence")
    $body.Add("")
    $body.Add((New-MachineReadableSummaryBlock -Fields $fields))
    $body.Add("")
    $body.Add("No credentials, cookies, tokens, env-file contents, or response bodies are recorded above - only step names, phase/failed_step/safe_error_code, and PASS/FAIL/NOT_RUN outcomes (see run-smoke-test.ps1's own header comment).")
    $reportFullPath = Join-Path $repoRoot $ReportPath
    Write-EvidenceReportAtomic -Path $reportFullPath -Content ($body -join "`n")
    Write-Host "Smoke evidence written to $ReportPath" -ForegroundColor Cyan
}

try {
    # Optional: fills in any of the required variables (below) that are
    # not already set in this process's own environment, from `.env.
    # test-environment` if present - a silent no-op if the file does not
    # exist (an already-exported shell value is never overwritten either
    # way, and the check right after this still fails safely if nothing
    # provided it).
    [void](Import-TestEnvFile -Path $EnvFile)

    # The seeded owner password comes EXCLUSIVELY from the environment -
    # never a committed fallback literal (Codex repair finding, MED-008
    # repair cycle). Fails fast, before any HTTP call, naming only the
    # missing variable - never its value. This throw is now INSIDE the
    # single try/finally below (Codex repair finding, MED-008 repair
    # cycle: a bare `exit 1` here used to skip the evidence writer
    # entirely) - the `finally` block always runs regardless.
    if ([string]::IsNullOrWhiteSpace($env:SEED_OWNER_PASSWORD)) {
        $script:failedStep = "preflight: SEED_OWNER_PASSWORD"
        $script:safeErrorCode = "missing_seed_owner_password"
        throw "SEED_OWNER_PASSWORD is not set. Set it to the seeded owner account's password before running this script (see docs/internal-testing.md)."
    }
    $OwnerPassword = $env:SEED_OWNER_PASSWORD
    $phase = "runtime"

    Test-Step "frontend responds" {
        $response = Invoke-WebRequest -Uri $FrontendUrl -TimeoutSec $TimeoutSeconds -UseBasicParsing
        if ($response.StatusCode -ne 200) { throw "expected HTTP 200, got $($response.StatusCode)" }
    }

    Test-Step "backend /health" {
        $response = Invoke-RestMethod -Uri "$BackendUrl/health" -TimeoutSec $TimeoutSeconds
        if ($response.status -ne "ok") { throw "expected status=ok, got $($response.status)" }
    }

    Test-Step "backend /ready" {
        $script:readyBody = Invoke-RestMethod -Uri "$BackendUrl/ready" -TimeoutSec $TimeoutSeconds
        if ($script:readyBody.status -notin @("ok", "degraded")) {
            throw "unexpected /ready status: $($script:readyBody.status)"
        }
    }

    Test-Step "migration head is current" {
        if (-not $readyBody.migration_up_to_date) {
            throw "migration_up_to_date is false - schema is not migrated to head"
        }
    }

    Test-Step "login succeeds" {
        $body = @{ email = $OwnerEmail; password = $OwnerPassword } | ConvertTo-Json
        $null = Invoke-RestMethod -Uri "$BackendUrl/api/v1/auth/login" -Method Post `
            -ContentType "application/json" -Body $body -SessionVariable session -TimeoutSec $TimeoutSeconds
        $script:session = $session
    }

    Test-Step "tenant context resolves" {
        $clinics = Invoke-RestMethod -Uri "$BackendUrl/api/v1/auth/clinics" -WebSession $session -TimeoutSec $TimeoutSeconds
        if (-not $clinics.items -or $clinics.items.Count -eq 0) { throw "no clinics returned for seeded owner account" }
        $script:tenantId = $clinics.items[0].tenant_id

        $csrfCookie = $session.Cookies.GetCookies($BackendUrl) | Where-Object { $_.Name -eq "csrf_token" }
        if (-not $csrfCookie) { throw "no csrf_token cookie set after login" }
        $script:csrfToken = $csrfCookie.Value

        $headers = @{ "X-CSRF-Token" = $script:csrfToken; "X-Tenant-Id" = $script:tenantId }
        $null = Invoke-RestMethod -Uri "$BackendUrl/api/v1/auth/select-clinic" -Method Post `
            -ContentType "application/json" -Body (@{ tenant_id = $script:tenantId } | ConvertTo-Json) `
            -Headers $headers -WebSession $session -TimeoutSec $TimeoutSeconds
    }

    Test-Step "patients endpoint succeeds" {
        $response = Invoke-RestMethod -Uri "$BackendUrl/api/v1/patients" -WebSession $session -TimeoutSec $TimeoutSeconds
        if ($null -eq $response.items) { throw "patients response missing 'items'" }
    }

    Test-Step "appointments endpoint succeeds" {
        $response = Invoke-RestMethod -Uri "$BackendUrl/api/v1/appointments" -WebSession $session -TimeoutSec $TimeoutSeconds
        if ($null -eq $response.items) { throw "appointments response missing 'items'" }
    }

    Test-Step "notification settings endpoint succeeds" {
        $response = Invoke-RestMethod -Uri "$BackendUrl/api/v1/notification-settings" -WebSession $session -TimeoutSec $TimeoutSeconds
        if ($null -eq $response.notifications_enabled -and $null -eq $response.tenant_id) {
            throw "unexpected notification-settings response shape"
        }
    }

    Test-Step "logout succeeds" {
        $headers = @{ "X-CSRF-Token" = $script:csrfToken }
        $response = Invoke-RestMethod -Uri "$BackendUrl/api/v1/auth/logout" -Method Post `
            -Headers $headers -WebSession $session -TimeoutSec $TimeoutSeconds
        if ($response.status -ne "ok") { throw "logout did not return status=ok" }
    }

    $overallResult = "PASS"
} catch {
    Write-Host "SMOKE TEST FAILED: $($_.Exception.Message)" -ForegroundColor Red
    $overallResult = "FAIL"
} finally {
    Write-SmokeEvidenceIfRequested
}

if ($overallResult -ne "PASS") { exit 1 }

Write-Host "All $stepNumber smoke-test steps passed." -ForegroundColor Green
exit 0
