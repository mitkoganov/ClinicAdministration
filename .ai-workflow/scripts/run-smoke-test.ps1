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
#
# Exit code is non-zero on the first failing step. Never dumps cookies,
# passwords, or response bodies that could contain PII - only concise
# PASS/FAIL lines and HTTP status codes.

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
    [string]$EnvFile = ".env.test-environment"
)

$ErrorActionPreference = "Stop"
$stepNumber = 0
$failed = $false

# Optional: fills in any of the required variables (below) that are not
# already set in this process's own environment, from `.env.test-
# environment` if present - a silent no-op if the file does not exist
# (an already-exported shell value is never overwritten either way, and
# the check right after this still fails safely if nothing provided it).
. (Join-Path $PSScriptRoot "lib\EnvFile.ps1")
[void](Import-TestEnvFile -Path $EnvFile)

# The seeded owner password comes EXCLUSIVELY from the environment -
# never a committed fallback literal (Codex repair finding, MED-008
# repair cycle). Fails fast, before any HTTP call, naming only the
# missing variable - never its value.
if ([string]::IsNullOrWhiteSpace($env:SEED_OWNER_PASSWORD)) {
    Write-Host "SEED_OWNER_PASSWORD is not set. Set it to the seeded owner account's password before running this script (see docs/internal-testing.md)." -ForegroundColor Red
    exit 1
}
$OwnerPassword = $env:SEED_OWNER_PASSWORD

function Test-Step {
    param(
        [string]$Name,
        [scriptblock]$Action
    )
    $script:stepNumber += 1
    try {
        & $Action
        Write-Host ("[{0}] PASS - {1}" -f $script:stepNumber, $Name) -ForegroundColor Green
    } catch {
        Write-Host ("[{0}] FAIL - {1}: {2}" -f $script:stepNumber, $Name, $_.Exception.Message) -ForegroundColor Red
        $script:failed = $true
        throw "Smoke test failed at step $($script:stepNumber): $Name"
    }
}

try {
    Test-Step "frontend responds" {
        $response = Invoke-WebRequest -Uri $FrontendUrl -TimeoutSec $TimeoutSeconds -UseBasicParsing
        if ($response.StatusCode -ne 200) { throw "expected HTTP 200, got $($response.StatusCode)" }
    }

    Test-Step "backend /health" {
        $response = Invoke-RestMethod -Uri "$BackendUrl/health" -TimeoutSec $TimeoutSeconds
        if ($response.status -ne "ok") { throw "expected status=ok, got $($response.status)" }
    }

    $readyBody = $null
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

    $session = $null
    Test-Step "login succeeds" {
        $body = @{ email = $OwnerEmail; password = $OwnerPassword } | ConvertTo-Json
        $null = Invoke-RestMethod -Uri "$BackendUrl/api/v1/auth/login" -Method Post `
            -ContentType "application/json" -Body $body -SessionVariable session -TimeoutSec $TimeoutSeconds
        $script:session = $session
    }

    $tenantId = $null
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
} catch {
    Write-Host "SMOKE TEST FAILED." -ForegroundColor Red
    exit 1
}

Write-Host "All $stepNumber smoke-test steps passed." -ForegroundColor Green
exit 0
