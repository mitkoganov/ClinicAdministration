// MED-008 repair cycle (Codex finding): the previous "e2e:evidence" npm
// script chained `playwright test && node convert-...` - shell `&&`
// means the converter (which writes playwright-validation.md, including
// on FAILURE) never ran at all whenever any Playwright test failed,
// since `playwright test` exits non-zero on a test failure. That is the
// exact same "evidence contract gap" this repair cycle fixed in
// run-smoke-test.ps1: the one case evidence matters most (a failure) is
// the one case it was never written. A plain shell operator fix
// (`;`/`&`) is not reliably cross-platform for npm scripts on Windows
// (cmd.exe vs POSIX sh semantics differ), so this is a small,
// dependency-free Node wrapper instead: runs Playwright, ALWAYS runs the
// converter afterward regardless of Playwright's own exit code, and
// exits with the converter's own exit code (which faithfully reflects
// the parsed JSON results, not merely "did the process crash").
//
// MED-008 repair cycle (Codex finding, later cycle): a crashed/killed
// Playwright invocation could leave `test-results/playwright-results.json`
// untouched from a PRIOR run - the converter would then read and
// evidence that stale JSON as if it belonged to THIS run, silently
// certifying a run that never actually happened. This wrapper now: (1)
// generates a fresh run identity before doing anything else; (2) deletes
// any pre-existing JSON before invoking Playwright, failing closed if
// deletion itself fails for a reason other than the file already being
// absent; (3) passes `--run-id`/`--started-at`/`--exit-code` to the
// converter, which independently re-verifies (see
// `evaluateJsonFreshness` in convert-playwright-json-to-evidence.ts)
// that the JSON it is about to trust was modified no earlier than this
// run's own start time before ever parsing it.

import { spawnSync } from "node:child_process";
import { existsSync, rmSync } from "node:fs";
import { execSync } from "node:child_process";
import { fileURLToPath } from "node:url";

export const PLAYWRIGHT_JSON_PATH = "test-results/playwright-results.json";
export const REPORT_PATH =
  "../reports/feature-med-008-internal-test-environment-e2e-stabilization/playwright-validation.md";

/** Mirrors app/lib/e2e-support.ts's uniqueRunId (not imported directly -
 * that module lives under the Next.js app tree with its own tsconfig
 * path resolution, while this script runs as a bare Node script - same
 * dependency-free approach, deliberately duplicated rather than adding a
 * cross-tree import). */
export function uniqueRunId(): string {
  return `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
}

/** `status` is null when the process was killed by a signal or never
 * started - "unknown" rather than fabricating a 0/1 that could be
 * misread as a genuine Playwright exit code. */
export function deriveExitCodeArg(status: number | null): string {
  return status !== null ? String(status) : "unknown";
}

function main(): void {
  const runId = uniqueRunId();
  const startedAt = new Date();
  const startedAtIso = startedAt.toISOString();

  let targetCommit = "unknown";
  try {
    targetCommit = execSync("git rev-parse HEAD", { cwd: `${process.cwd()}/..` }).toString().trim();
  } catch {
    // Non-fatal - the converter independently records its own git_commit
    // from the same command; this is only for this wrapper's own log line.
  }

  console.log(
    `[run-e2e-with-evidence] run_id=${runId} started_at_utc=${startedAtIso} ` +
      `target_commit=${targetCommit} json_path=${PLAYWRIGHT_JSON_PATH}`,
  );

  // MED-008 repair cycle (Codex finding): delete any stale JSON left
  // over from a prior run BEFORE invoking Playwright, so a crash during
  // THIS run can never leave a leftover (possibly PASS-shaped) JSON for
  // the converter to mistakenly trust as fresh. Fail closed: if the file
  // exists but cannot be removed, stop here rather than silently
  // proceeding with an ambiguous pre-existing file on disk.
  if (existsSync(PLAYWRIGHT_JSON_PATH)) {
    try {
      rmSync(PLAYWRIGHT_JSON_PATH);
    } catch (err) {
      console.error(
        `[run-e2e-with-evidence] Failed to delete the prior ${PLAYWRIGHT_JSON_PATH} before starting ` +
          `Playwright: ${err instanceof Error ? err.message : String(err)}. Refusing to run - a stale ` +
          `result file must never be left in place for a new run to potentially reuse.`,
      );
      process.exit(1);
    }
  }

  const playwrightResult = spawnSync("npx", ["playwright", "test"], {
    stdio: "inherit",
    shell: process.platform === "win32",
  });
  if (playwrightResult.error) {
    console.error(`Failed to launch Playwright: ${playwrightResult.error.message}`);
  }
  const exitCodeArg = deriveExitCodeArg(playwrightResult.status);

  const converterResult = spawnSync(
    "node",
    [
      "scripts/convert-playwright-json-to-evidence.ts",
      PLAYWRIGHT_JSON_PATH,
      REPORT_PATH,
      "--run-id",
      runId,
      "--started-at",
      startedAtIso,
      "--exit-code",
      exitCodeArg,
    ],
    { stdio: "inherit", shell: process.platform === "win32" },
  );
  if (converterResult.error) {
    console.error(`Failed to launch the evidence converter: ${converterResult.error.message}`);
    process.exit(1);
  }

  process.exit(converterResult.status ?? 1);
}

// Only runs when invoked directly (`node scripts/run-e2e-with-evidence.ts`)
// - never when imported by a check script exercising the pure functions
// above (same entry-point guard convert-playwright-json-to-evidence.ts
// already uses).
if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  main();
}
