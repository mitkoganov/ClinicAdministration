# MED-008 repair cycle (Codex tooling finding): docs told operators to
# copy `.env.test-environment.example` to `.env.test-environment`, but no
# script or documented command ever actually read that file - Docker
# Compose only auto-loads a plain `.env`, so the file was silently inert
# unless the operator ALSO manually exported every variable by hand.
#
# For scripts that invoke `docker compose` directly, the real fix is
# simply passing Compose's own native `--env-file <path>` flag (see the
# `-EnvFile` parameter on run-reset/backup/restore-test-environment.ps1) -
# no custom parsing needed there.
#
# This file is for the OTHER case: a script (run-smoke-test.ps1) that
# talks to the running stack over plain HTTP and never invokes `docker
# compose` itself, so it needs its OWN copy of variables like
# `SEED_OWNER_PASSWORD` in ITS OWN process environment. `Import-TestEnvFile`
# is a minimal, safe parser for exactly that case:
#   - never uses Invoke-Expression or any other form of evaluating the
#     file's content as code;
#   - never logs a value (only variable NAMES, if anything, and only via
#     the caller's own choice of what to print);
#   - never overwrites a variable ALREADY set in the calling process's
#     environment - an explicit `$env:X = ...` or already-exported shell
#     value always wins over the file, so shell-export-only workflows
#     keep working exactly as before;
#   - treats a missing file as a normal, silent no-op (the caller may
#     still have everything it needs via already-exported variables; the
#     existing per-variable fail-fast checks are what actually enforce
#     "safe failure" if something required truly ends up unset).

function Import-TestEnvFile {
    param(
        [string]$Path = ".env.test-environment"
    )

    if (-not (Test-Path -LiteralPath $Path)) {
        return 0
    }

    # Parse the whole file into a plain hashtable first - a later
    # duplicate KEY within the file overwrites an earlier one (documented,
    # deterministic policy), with zero effect on the process environment
    # until parsing is complete.
    $parsed = @{}
    $lineNumber = 0
    foreach ($rawLine in Get-Content -LiteralPath $Path) {
        $lineNumber += 1
        $line = $rawLine.Trim()

        if ($line.Length -eq 0 -or $line.StartsWith("#")) {
            continue
        }

        $eqIndex = $line.IndexOf("=")
        if ($eqIndex -lt 1) {
            Write-Host "Import-TestEnvFile: skipping malformed line $lineNumber in '$Path' (expected KEY=value)." -ForegroundColor Yellow
            continue
        }

        $key = $line.Substring(0, $eqIndex).Trim()
        if ($key -notmatch '^[A-Za-z_][A-Za-z0-9_]*$') {
            Write-Host "Import-TestEnvFile: skipping malformed line $lineNumber in '$Path' (invalid variable name)." -ForegroundColor Yellow
            continue
        }

        $value = $line.Substring($eqIndex + 1).Trim()
        if ($value.Length -ge 2) {
            $isDoubleQuoted = $value.StartsWith('"') -and $value.EndsWith('"')
            $isSingleQuoted = $value.StartsWith("'") -and $value.EndsWith("'")
            if ($isDoubleQuoted -or $isSingleQuoted) {
                $value = $value.Substring(1, $value.Length - 2)
            }
        }

        $parsed[$key] = $value
    }

    # Only NOW touch the process environment - and only for a key that
    # was NOT already set before this call (an explicit shell export
    # always wins over the file, so shell-export-only workflows keep
    # working exactly as before).
    $loadedCount = 0
    foreach ($key in $parsed.Keys) {
        $existing = [Environment]::GetEnvironmentVariable($key, "Process")
        if ($null -ne $existing) {
            continue
        }
        Set-Item -Path "env:$key" -Value $parsed[$key]
        $loadedCount += 1
    }

    return $loadedCount
}
