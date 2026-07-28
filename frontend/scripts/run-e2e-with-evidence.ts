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

import { spawnSync } from "node:child_process";

const playwrightResult = spawnSync("npx", ["playwright", "test"], {
  stdio: "inherit",
  shell: process.platform === "win32",
});
if (playwrightResult.error) {
  console.error(`Failed to launch Playwright: ${playwrightResult.error.message}`);
}

const converterResult = spawnSync(
  "node",
  [
    "scripts/convert-playwright-json-to-evidence.ts",
    "test-results/playwright-results.json",
    "../reports/feature-med-008-internal-test-environment-e2e-stabilization/playwright-validation.md",
  ],
  { stdio: "inherit", shell: process.platform === "win32" },
);
if (converterResult.error) {
  console.error(`Failed to launch the evidence converter: ${converterResult.error.message}`);
  process.exit(1);
}

process.exit(converterResult.status ?? 1);
