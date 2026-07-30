// Focused executable check (MED-008 repair cycle, Codex finding) - same
// dependency-free assertion-script approach as every other
// scripts/check-*.ts in this repository, run via
// `npm run check:e2e-evidence-wrapper`.
//
// Exercises run-e2e-with-evidence.ts's own pure helpers directly, plus a
// real crash-simulation integration scenario: a stubbed `npx` on PATH
// that exits non-zero WITHOUT ever writing a fresh Playwright JSON,
// confirming the wrapper (a) refuses to let a stale prior-run JSON
// survive, and (b) still produces FAIL evidence with the correct
// phase/safe_error_code rather than crashing silently or leaving no
// evidence at all.

import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { deriveExitCodeArg, PLAYWRIGHT_JSON_PATH, REPORT_PATH, uniqueRunId } from "./run-e2e-with-evidence.ts";

function assertEqual(actual: unknown, expected: unknown, message: string): void {
  if (actual !== expected) {
    throw new Error(`${message}: expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`);
  }
}

function assertTruthy(actual: unknown, message: string): void {
  if (!actual) throw new Error(message);
}

function testUniqueRunIdFormat(): void {
  const id = uniqueRunId();
  assertTruthy(/^[a-z0-9]+$/i.test(id), "uniqueRunId must produce an alphanumeric identifier");
  assertTruthy(id.length >= 8, "uniqueRunId must produce a reasonably collision-resistant length");
}

function testUniqueRunIdIsUnlikelyToCollide(): void {
  const a = uniqueRunId();
  const b = uniqueRunId();
  assertTruthy(a !== b, "two consecutive uniqueRunId() calls must not produce the same identifier");
}

function testDeriveExitCodeArgZero(): void {
  assertEqual(deriveExitCodeArg(0), "0", "a clean Playwright exit must be recorded as '0', never omitted");
}
function testDeriveExitCodeArgNonZero(): void {
  assertEqual(deriveExitCodeArg(1), "1", "a failing Playwright exit code must be recorded verbatim");
}
function testDeriveExitCodeArgNullIsUnknown(): void {
  assertEqual(deriveExitCodeArg(null), "unknown", "a signal-killed/never-started process must report 'unknown', never a fabricated 0/1");
}

// --- Crash-simulation integration scenario (Part D item 16/17): a
// stubbed `npx` that crashes without ever writing a fresh JSON must
// still yield FAIL evidence, never a reused stale prior-run JSON.

function testCrashedPlaywrightNeverReusesStaleJsonAndProducesFailEvidence(): void {
  const frontendDir = join(import.meta.dirname, "..");
  const jsonAbsPath = join(frontendDir, PLAYWRIGHT_JSON_PATH);
  // REPORT_PATH ("../reports/.../playwright-validation.md") is resolved
  // by the converter relative to ITS OWN cwd, which is the wrapper's
  // process.cwd() - frontendDir in this test, matching real usage.
  const reportAbsPath = join(frontendDir, REPORT_PATH);

  const staleMarker = `STALE-MARKER-${uniqueRunId()}`;
  const jsonDir = join(frontendDir, "test-results");
  if (!existsSync(jsonDir)) mkdirSync(jsonDir, { recursive: true });

  const hadPriorReport = existsSync(reportAbsPath);
  const priorReportContent = hadPriorReport ? readFileSync(reportAbsPath, "utf8") : null;

  // Seed a stale, PASS-shaped JSON left over from an imagined prior run -
  // this must NEVER be reused as this run's evidence.
  writeFileSync(
    jsonAbsPath,
    JSON.stringify({
      suites: [],
      stats: { expected: 1, unexpected: 0, skipped: 0, flaky: 0 },
      __marker: staleMarker,
    }),
    "utf8",
  );

  const stubBinDir = mkdtempSync(join(tmpdir(), "med008-stub-npx-"));
  try {
    // A stubbed `npx` that simulates a crashed/killed Playwright process:
    // exits non-zero and never writes test-results/playwright-results.json.
    writeFileSync(join(stubBinDir, "npx.cmd"), "@echo off\r\nexit /b 1\r\n", "utf8");
    writeFileSync(join(stubBinDir, "npx"), "#!/bin/sh\nexit 1\n", { mode: 0o755 });

    const separator = process.platform === "win32" ? ";" : ":";
    const result = spawnSync("node", ["scripts/run-e2e-with-evidence.ts"], {
      cwd: frontendDir,
      env: { ...process.env, PATH: `${stubBinDir}${separator}${process.env.PATH ?? ""}` },
      encoding: "utf8",
    });

    assertTruthy(result.status !== 0, "the wrapper must exit non-zero when Playwright never produced a fresh JSON");
    assertTruthy(existsSync(reportAbsPath), "the wrapper must still write playwright-validation.md even when Playwright itself crashed");

    const reportContent = readFileSync(reportAbsPath, "utf8");
    assertTruthy(!reportContent.includes(staleMarker), "the stale prior-run JSON's content must never leak into the evidence report");
    assertTruthy(reportContent.includes("overall_result: FAIL"), "a crashed Playwright run with no fresh JSON must report overall_result: FAIL");
    assertTruthy(reportContent.includes("phase: playwright_execution"), "a missing fresh JSON must report phase: playwright_execution");
    assertTruthy(reportContent.includes("safe_error_code: PLAYWRIGHT_RESULT_MISSING"), "a missing fresh JSON must report safe_error_code: PLAYWRIGHT_RESULT_MISSING");
    assertTruthy(!existsSync(jsonAbsPath), "the stale JSON must have been deleted before Playwright ran and never recreated by the crashed stub");
  } finally {
    rmSync(stubBinDir, { recursive: true, force: true });
    if (existsSync(jsonAbsPath)) rmSync(jsonAbsPath, { force: true });
    if (priorReportContent !== null) {
      writeFileSync(reportAbsPath, priorReportContent, "utf8");
    } else if (existsSync(reportAbsPath)) {
      rmSync(reportAbsPath, { force: true });
    }
  }
}

const checks: Array<() => void> = [
  testUniqueRunIdFormat,
  testUniqueRunIdIsUnlikelyToCollide,
  testDeriveExitCodeArgZero,
  testDeriveExitCodeArgNonZero,
  testDeriveExitCodeArgNullIsUnknown,
  testCrashedPlaywrightNeverReusesStaleJsonAndProducesFailEvidence,
];

let failures = 0;
for (const check of checks) {
  try {
    check();
    console.log(`PASS ${check.name}`);
  } catch (err) {
    failures += 1;
    console.error(`FAIL ${check.name}: ${err instanceof Error ? err.message : err}`);
  }
}

if (failures > 0) {
  console.error(`${failures} check(s) failed.`);
  process.exit(1);
}
console.log(`All ${checks.length} checks passed.`);
