// Focused executable check (MED-008 repair cycle, Codex tooling
// finding) - same dependency-free assertion-script approach as every
// other scripts/check-*.ts in this repository, run via
// `npm run check:test-env-hostname-and-envfile-policy`.
//
// Covers two related regressions this repair cycle fixed:
//
// 1. Hostname consistency: playwright.config.ts's baseURL and
//    e2e/accounts.ts's BACKEND_URL must both default to "localhost" -
//    NEVER "127.0.0.1" - because the backend is reached at
//    NEXT_PUBLIC_API_BASE_URL="http://localhost:8000". A browser treats
//    "localhost" and "127.0.0.1" as different SITES for SameSite cookie
//    purposes, so a session cookie set while logging in against one
//    silently does not get sent on a request made against the other -
//    this broke `owner-core-flow.spec.ts` when the two disagreed.
// 2. The `.env.test-environment` loader (e2e/load-test-env-file.ts)
//    never overwrites an already-set process.env variable, is a no-op
//    when the file is absent, and correctly applies last-occurrence-
//    wins for a duplicate key within the file.

import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { loadTestEnvFileIfPresent } from "../e2e/load-test-env-file.ts";

const __dirname = dirname(fileURLToPath(import.meta.url));

function assertEqual(actual: unknown, expected: unknown, message: string): void {
  if (actual !== expected) {
    throw new Error(`${message}: expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`);
  }
}

function readSource(relativePath: string): string {
  return readFileSync(join(__dirname, "..", relativePath), "utf8");
}

function testPlaywrightConfigDefaultsToLocalhost(): void {
  // Checks the actual default VALUE, not prose - the file's own
  // comments legitimately mention "127.0.0.1" to explain why it must
  // never be the default (a real regression this repair fixed).
  const source = readSource("playwright.config.ts");
  assertEqual(
    source.includes('?? "http://localhost:3000"'),
    true,
    "playwright.config.ts baseURL must default to http://localhost:3000",
  );
  assertEqual(
    /baseURL:\s*process\.env\.PLAYWRIGHT_BASE_URL\s*\?\?\s*"http:\/\/127\.0\.0\.1:3000"/.test(source),
    false,
    "playwright.config.ts baseURL must not default to 127.0.0.1",
  );
}

function testAccountsDefaultsToLocalhost(): void {
  const source = readSource("e2e/accounts.ts");
  assertEqual(
    source.includes('?? "http://localhost:8000"'),
    true,
    "e2e/accounts.ts BACKEND_URL must default to http://localhost:8000",
  );
  assertEqual(
    /BACKEND_URL\s*=\s*process\.env\.PLAYWRIGHT_BACKEND_URL\s*\?\?\s*"http:\/\/127\.0\.0\.1:8000"/.test(source),
    false,
    "e2e/accounts.ts BACKEND_URL must not default to 127.0.0.1",
  );
}

function withTempDir(fn: (dir: string) => void): void {
  const dir = mkdtempSync(join(tmpdir(), "check-test-env-hostname-"));
  try {
    fn(dir);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

function testLoaderIsNoOpWhenFileMissing(): void {
  withTempDir((dir) => {
    const count = loadTestEnvFileIfPresent(join(dir, "does-not-exist"));
    assertEqual(count, 0, "missing env file must load zero variables");
  });
}

function testLoaderFillsMissingVariable(): void {
  withTempDir((dir) => {
    const path = join(dir, ".env.test-environment");
    writeFileSync(path, "CHECK_ENVFILE_TEST_VAR=from-file\n", "utf8");
    delete process.env.CHECK_ENVFILE_TEST_VAR;
    const count = loadTestEnvFileIfPresent(path);
    assertEqual(count, 1, "one variable should be loaded");
    assertEqual(process.env.CHECK_ENVFILE_TEST_VAR, "from-file", "value should come from the file");
    delete process.env.CHECK_ENVFILE_TEST_VAR;
  });
}

function testLoaderNeverOverwritesAnAlreadySetVariable(): void {
  withTempDir((dir) => {
    const path = join(dir, ".env.test-environment");
    writeFileSync(path, "CHECK_ENVFILE_TEST_VAR=from-file\n", "utf8");
    process.env.CHECK_ENVFILE_TEST_VAR = "already-set-by-shell";
    const count = loadTestEnvFileIfPresent(path);
    assertEqual(count, 0, "an already-set variable must not be counted as loaded");
    assertEqual(
      process.env.CHECK_ENVFILE_TEST_VAR,
      "already-set-by-shell",
      "an already-set variable must never be overwritten by the file",
    );
    delete process.env.CHECK_ENVFILE_TEST_VAR;
  });
}

function testLoaderLastDuplicateKeyWins(): void {
  withTempDir((dir) => {
    const path = join(dir, ".env.test-environment");
    writeFileSync(path, "CHECK_ENVFILE_TEST_VAR=first\nCHECK_ENVFILE_TEST_VAR=second\n", "utf8");
    delete process.env.CHECK_ENVFILE_TEST_VAR;
    loadTestEnvFileIfPresent(path);
    assertEqual(process.env.CHECK_ENVFILE_TEST_VAR, "second", "the later duplicate key must win");
    delete process.env.CHECK_ENVFILE_TEST_VAR;
  });
}

function testLoaderIgnoresCommentsAndBlankLines(): void {
  withTempDir((dir) => {
    const path = join(dir, ".env.test-environment");
    writeFileSync(path, "# a comment\n\nCHECK_ENVFILE_TEST_VAR=value\n", "utf8");
    delete process.env.CHECK_ENVFILE_TEST_VAR;
    const count = loadTestEnvFileIfPresent(path);
    assertEqual(count, 1, "comments/blank lines must not be counted");
    assertEqual(process.env.CHECK_ENVFILE_TEST_VAR, "value", "the real value must still load");
    delete process.env.CHECK_ENVFILE_TEST_VAR;
  });
}

const checks: Array<() => void> = [
  testPlaywrightConfigDefaultsToLocalhost,
  testAccountsDefaultsToLocalhost,
  testLoaderIsNoOpWhenFileMissing,
  testLoaderFillsMissingVariable,
  testLoaderNeverOverwritesAnAlreadySetVariable,
  testLoaderLastDuplicateKeyWins,
  testLoaderIgnoresCommentsAndBlankLines,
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
